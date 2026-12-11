using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace VoMSupport;

internal sealed record ReproductionRequest(string Check, string RequestId, string Release = "");
internal sealed record ReproductionCheck(string Name, string Coverage, string Basis);
internal sealed record ReproductionResult(string Check, string State, string Coverage, string Basis,
    string JobId = "", string PlayerRelease = "", int? ExitCode = null);

internal sealed class DesktopReproduction(ProjectWorkspace project, ILogger<DesktopReproduction> log)
{
    // 只向客服开放有对应玩家版本入口的检查。开发构建不作为玩家包实测的替代。
    public static readonly ReproductionCheck[] Checks = [
        new("PlayerBuffDuration", "Buff 倒计时显示、刷新、移除及错误回包处理", "已核验 Windows 玩家包，隔离协议夹具；不测服务端攻防数值"),
    ];

    public string CurrentPlayerRelease() => CurrentPlayerRelease(project.ActiveRoot);

    private static string CurrentPlayerRelease(string? workspace)
    {
        if (workspace is null || !File.Exists(Path.Combine(workspace, "tools", "Start-AgentBridge.ps1")))
            return "";
        try
        {
            using var settings = JsonDocument.Parse(File.ReadAllText(Path.Combine(workspace,
                ".build/vom-support/floating/player-package.json")));
            var gameRoot = Read(settings.RootElement, "gameRoot");
            if (!Path.IsPathFullyQualified(gameRoot))
                return "";
            using var active = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(gameRoot, "state/active.json")));
            var release = Read(active.RootElement.GetProperty("current"), "releaseId");
            return Regex.IsMatch(release, "^win-[a-z0-9-]{1,60}$") ? release : "";
        }
        catch (Exception error) when (error is IOException or JsonException or KeyNotFoundException or UnauthorizedAccessException)
        { return ""; }
    }

    public async Task<ReproductionResult?> Run(ReproductionRequest input, CancellationToken stop)
    {
        var check = Array.Find(Checks, check => check.Name == input.Check);
        if (check is null || input.RequestId is not { Length: 32 } || !Regex.IsMatch(input.RequestId, "^[a-f0-9]{32}$"))
            return null;
        // 一次实测始终跟随发起时的工作区，路径切换不改变进行中的任务。
        var workspace = project.ActiveRoot;
        var release = CurrentPlayerRelease(workspace);
        if (workspace is null || release.Length == 0 || release != input.Release)
            return new(check.Name, "version-unavailable", check.Coverage, check.Basis);

        using var budget = CancellationTokenSource.CreateLinkedTokenSource(stop);
        budget.CancelAfter(TimeSpan.FromSeconds(47));
        var ct = budget.Token;
        var jobId = "";
        try
        {
            await Call(workspace, "qijimu_status", new { }, ct);
            var job = await Call(workspace, "qijimu_check", new { step = check.Name, filter = release, requestKey = "support-" + input.RequestId }, ct);
            jobId = Read(job, "jobId");
            if (!Regex.IsMatch(jobId, "^[a-f0-9]{32}$"))
                return new(check.Name, "unavailable", check.Coverage, check.Basis);
            // 超出本轮等待预算时，应用可用同一 jobId 继续读取回执。
            while (true)
            {
                await Task.Delay(TimeSpan.FromSeconds(2), ct);
                var status = Receipt(workspace, jobId);
                if (status is not null && status.State != "pending")
                    return status;
            }
        }
        catch (OperationCanceledException) when (!stop.IsCancellationRequested)
        {
            log.LogInformation("玩家包专项等待超时，桥接是否受理 {Accepted}。", jobId.Length > 0);
            return new(check.Name, jobId.Length > 0 ? "pending" : "unavailable", check.Coverage, check.Basis, jobId, release);
        }
        catch (Exception error) when (error is IOException or JsonException or InvalidOperationException or
            System.ComponentModel.Win32Exception or KeyNotFoundException)
        {
            log.LogInformation("玩家包专项未受理，错误类型 {Type}。", error.GetType().Name);
            return new(check.Name, "unavailable", check.Coverage, check.Basis, jobId, release);
        }
    }

    public ReproductionResult? Receipt(string jobId) => project.ActiveRoot is { } root ? Receipt(root, jobId) : null;

    private static ReproductionResult? Receipt(string workspace, string jobId)
    {
        if (!Regex.IsMatch(jobId, "^[a-f0-9]{32}$"))
            return null;
        try
        {
            var receipt = Path.Combine(workspace, ".build/agent-bridge/jobs", jobId + ".json");
            using var doc = JsonDocument.Parse(File.ReadAllBytes(receipt));
            var job = doc.RootElement;
            var arguments = job.GetProperty("arguments");
            var check = Array.Find(Checks, check => check.Name == Read(arguments, "step"));
            if (Read(job, "action") != "qijimu_check" || check is null ||
                !Read(arguments, "requestKey").StartsWith("support-", StringComparison.Ordinal))
                return null;
            var release = Read(arguments, "filter");
            var state = Read(job, "state");
            var result = job.TryGetProperty("result", out var value) ? value : job;
            int? exit = result.TryGetProperty("exitCode", out var code) && code.TryGetInt32(out var number) ? number : null;
            var proof = Path.Combine(workspace, ".build/vom-support/player-package/runs", jobId, "result.json");
            // 桥接成功还须有专项的完成回执，避免把没有跑过断言的任务作为实测。
            if (state == "Succeeded" && (exit != 0 || !File.Exists(proof)))
                state = "Unknown";
            return new(check.Name, state is "Succeeded" or "Failed" or "Unknown" ? state : "pending",
                check.Coverage, check.Basis, jobId, release, exit);
        }
        catch (Exception error) when (error is IOException or JsonException or KeyNotFoundException or UnauthorizedAccessException)
        { return null; }
    }

    private async Task<JsonElement> Call(string workspace, string tool, object arguments, CancellationToken ct)
    {
        var host = Path.Combine(Environment.SystemDirectory, "WindowsPowerShell/v1.0/powershell.exe");
        var info = new ProcessStartInfo(host) { UseShellExecute = false, CreateNoWindow = true,
            WorkingDirectory = workspace, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8 };
        foreach (var arg in new[] { "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            Path.Combine(workspace, "tools/Start-AgentBridge.ps1"), "-Workspace", workspace,
            "-Call", tool, "-ArgumentsJson", JsonSerializer.Serialize(arguments) })
            info.ArgumentList.Add(arg);
        using var process = Process.Start(info) ?? throw new IOException("项目桥接未启动。");
        var stdout = process.StandardOutput.ReadToEndAsync(ct);
        var stderr = process.StandardError.ReadToEndAsync(ct);
        try { await process.WaitForExitAsync(ct); }
        catch (OperationCanceledException)
        {
            // 只结束本次桥接 CLI，已经登记的专项由桥接自己的任务管理继续运行。
            try { process.Kill(); } catch (InvalidOperationException) { }
            throw;
        }
        var diagnostic = (await stderr).Split('\n', StringSplitOptions.RemoveEmptyEntries).LastOrDefault()?.Trim();
        if (process.ExitCode != 0)
        {
            log.LogInformation("项目桥接 {Tool} 退出码 {ExitCode}，桥接诊断 {Diagnostic}。", tool, process.ExitCode,
                diagnostic is { Length: <= 300 } ? diagnostic : "参见项目桥接构建日志");
            throw new IOException("项目桥接返回失败。");
        }
        using var document = JsonDocument.Parse(await stdout);
        return document.RootElement.Clone();
    }

    private static string Read(JsonElement row, string key) =>
        row.ValueKind == JsonValueKind.Object && row.TryGetProperty(key, out var value) &&
        value.ValueKind == JsonValueKind.String ? value.GetString() ?? "" : "";
}
