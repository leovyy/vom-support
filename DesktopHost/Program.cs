using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Security.Cryptography;
using System.Text.Json;

[SupportedOSPlatform("windows")]
internal static partial class Program
{
    [LibraryImport("user32.dll", EntryPoint = "MessageBoxW", StringMarshalling = StringMarshalling.Utf16)]
    private static partial int ShowMessage(IntPtr hwnd, string message, string caption, uint flags);

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length == 5 && args[0] == "--apply-update")
        {
            PortableUpdate.Apply(args).GetAwaiter().GetResult();
            return 0;
        }
        if (args.Length == 2 && args[0] == "--prepare-install")
            return DesktopInstance.PrepareInstall(args[1]);
        if (args.Length == 3 && args[0] == "--read-player-classes")
            return PlayerFacts.ReadClasses(args[1], args[2]);
        using var instance = new Mutex(false, DesktopInstance.MutexName);
        var acquired = false;
        try
        {
            acquired = DesktopInstance.Acquire(instance, 0);
            string? previousApp = null;
            if (!acquired)
            {
                var result = DesktopInstance.Reopen(instance, out previousApp);
                if (result == DesktopInstance.OpenResult.Revealed)
                    return 0;
                if (result == DesktopInstance.OpenResult.Unavailable)
                    throw new InvalidOperationException("客服助手进程未能显示悬浮球。若稍后仍不可见，请退出任务管理器中的“魔之谷客服”后重新打开。");
                acquired = true;
            }
            using var show = new EventWaitHandle(false, EventResetMode.AutoReset, DesktopInstance.ShowName);
            using var displayed = new EventWaitHandle(false, EventResetMode.ManualReset, DesktopInstance.DisplayedName);
            Run(previousApp).GetAwaiter().GetResult();
            return 0;
        }
        catch (Exception error)
        {
            ShowMessage(IntPtr.Zero, error.Message, "魔之谷客服", 0x10);
            return 1;
        }
        finally { if (acquired) instance.ReleaseMutex(); }
    }

    private static async Task Run(string? previousApp)
    {
        var appRoot = AppContext.BaseDirectory;
        var project = FindWorkspace(appRoot) ?? (previousApp is null ? null : FindWorkspace(previousApp));
        var profile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoMSupport");
        var projectSettings = Path.Combine(profile, "project-settings.json");
        var existingRuntime = project is null ? null : Path.Combine(project, ".build", "vom-support", "floating");
        // 有旧档时继续使用已被项目忽略的开发运行目录；新安装统一写入 Windows 本机目录。
        var runtime = existingRuntime is not null && HasRuntime(existingRuntime) ? existingRuntime : profile;
        Directory.CreateDirectory(Path.Combine(runtime, "客服归档", "聊天截图"));
        Directory.CreateDirectory(Path.Combine(runtime, "jobs"));
        var portable = Path.Combine(appRoot, "backend", "VoMSupport.exe");
        var support = File.Exists(portable) || project is null ? Path.Combine(appRoot, "backend") : Path.Combine(project, "tools", "VoMSupport");
        var dotnet = project is null ? "" : Path.Combine(project, "Environment", "Development", "Tools", "dotnet", "dotnet.exe");
        var dll = Path.Combine(appRoot, "backend", "VoMSupport.dll");
        var desktop = Path.Combine(appRoot, "ui", "VoMSupportFloat.exe");
        var desktopEntry = Path.Combine(appRoot, "ui", "floating_support.py");
        var packagedPython = Path.Combine(appRoot, "ui", "python", "pythonw.exe");
        var bundled = File.Exists(packagedPython);
        var python = bundled ? packagedPython : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "Programs", "Python", "Python312", "pythonw.exe");
        var agent = Path.Combine(appRoot, "agent", "support-agent.mjs");
        var frozenUi = File.Exists(desktop);
        if (!(File.Exists(portable) || File.Exists(dotnet) && File.Exists(dll)) || !File.Exists(agent) ||
            !(frozenUi || File.Exists(python) && File.Exists(desktopEntry)))
            throw new InvalidOperationException("客服应用组件缺失，请打开本机工作区中的完整应用目录。");
        var key = Convert.ToBase64String(RandomNumberGenerator.GetBytes(32));
        const int port = 5208;
        var origin = $"http://127.0.0.1:{port}";
        var backend = File.Exists(portable) ? Hidden(portable, appRoot, "--contentRoot", support, "--urls", origin)
            : Hidden(dotnet, project!, dll, "--contentRoot", support, "--urls", origin);
        backend.Environment["VOM_SUPPORT_CONFIG"] = "";
        backend.Environment["Support__Demo"] = "false";
        backend.Environment["Support__Archive__Enabled"] = "false";
        backend.Environment["Support__WeCom__CorpId"] = "";
        backend.Environment["Support__Desktop__Token"] = key;
        backend.Environment["Support__Desktop__ProjectSettings"] = projectSettings;
        backend.Environment["Support__Desktop__ProjectRoot"] = project ?? "";
        backend.Environment["Support__DataDirectory"] = Path.Combine(runtime, $"state-{port}");
        backend.Environment.Remove("VOM_AGENT_API_KEY");
        backend.Environment.Remove("DEEPSEEK_API_KEY");
        var rg = Path.Combine(appRoot, "tools", "rg.exe");
        if (File.Exists(rg))
            backend.Environment["Support__Desktop__Ripgrep"] = rg;
        var export = Path.Combine(runtime, "history");
        var oldExport = existingRuntime is null ? "" : Path.Combine(existingRuntime, "..", "moect-export");
        if (!File.Exists(Path.Combine(export, "html-baseline-local.jsonl")) && Directory.Exists(oldExport))
            export = Path.GetFullPath(oldExport);
        var baseline = Path.Combine(export, "html-baseline-local.jsonl");
        var title = "";
        if (File.Exists(baseline))
        {
            using var json = JsonDocument.Parse(File.ReadLines(baseline).First());
            var metadata = json.RootElement.GetProperty("metadata");
            backend.Environment["Support__MoectHistory__Directory"] = export;
            backend.Environment["Support__MoectHistory__Session"] = metadata.GetProperty("session").GetString();
            title = metadata.GetProperty("name").GetString() ?? "";
        }
        using var client = new HttpClient(new HttpClientHandler { UseProxy = false }) { Timeout = TimeSpan.FromMilliseconds(700) };
        if (await Ready(client, origin))
            throw new InvalidOperationException($"端口 {port} 正被旧版客服服务使用。");
        using var server = Process.Start(backend) ?? throw new InvalidOperationException("无法启动客服数据服务。");
        using var stopUpdates = new CancellationTokenSource();
        var updater = new PortableUpdate(appRoot, runtime);
        var updateTask = updater.Watch(stopUpdates.Token);
        try
        {
            var listening = false;
            for (var attempt = 0; attempt < 35 && !server.HasExited; attempt++)
            {
                listening = await Ready(client, origin);
                if (listening) break;
                await Task.Delay(200);
            }
            if (!listening)
                throw new InvalidOperationException("本机客服数据服务没有就绪。");
            var ui = frozenUi ? Hidden(desktop, appRoot, "--port", port.ToString()) :
                Hidden(python, appRoot, "-E", "-s", "-B", desktopEntry, "--port", port.ToString());
            ui.Environment["VOM_DESKTOP_KEY"] = key;
            ui.Environment["VOM_FLOAT_RUNTIME"] = runtime;
            ui.Environment["VOM_DESKTOP_HOST"] = Environment.ProcessPath ?? "";
            // 打开快捷方式时由原窗口处理唤回，避免启动第二个后台或重建现有草稿。
            ui.Environment["VOM_FLOAT_ACTIVATION"] = DesktopInstance.ShowName;
            ui.Environment["VOM_FLOAT_ACTIVATION_ACK"] = DesktopInstance.DisplayedName;
            if (project is null && !File.Exists(projectSettings))
                ui.Environment["VOM_FLOAT_PROJECT_SETUP"] = "1";
            if (bundled)
                ui.Environment["VOM_PORTABLE_RUNTIME"] = "1";
            if (File.Exists(Path.Combine(appRoot, "release.json")))
                ui.Environment["VOM_FLOAT_UPDATES"] = Path.Combine(runtime, "updates");
            ui.Environment["VOM_AGENT_WORKER"] = agent;
            ui.Environment["VOM_AGENT_NODE"] = Path.Combine(appRoot, "agent", "node.exe");
            var mcp = Path.Combine(appRoot, "mcp", "VoMSupportMcp.exe");
            if (File.Exists(mcp))
                ui.Environment["VOM_MCP_EXECUTABLE"] = mcp;
            ui.Environment["Support__Desktop__HistoryTitle"] = title;
            ApplyModelConfig(ui);
            using var ball = Process.Start(ui) ?? throw new InvalidOperationException("无法打开客服悬浮球。");
            await ball.WaitForExitAsync();
            if (ball.ExitCode != 0)
                throw new InvalidOperationException("客服悬浮球运行失败。");
        }
        finally
        {
            // 只结束本应用启动的服务，微信与其他客服实例保持原状。
            if (!server.HasExited)
            {
                server.Kill(entireProcessTree: true);
                await server.WaitForExitAsync();
            }
            stopUpdates.Cancel();
            try { await updateTask; } catch (OperationCanceledException) { }
            updater.Finish();
        }
    }

    private static ProcessStartInfo Hidden(string executable, string directory, params string[] arguments)
    {
        var info = new ProcessStartInfo(executable) { UseShellExecute = false, CreateNoWindow = true,
            WorkingDirectory = directory };
        foreach (var argument in arguments) info.ArgumentList.Add(argument);
        return info;
    }

    private static async Task<bool> Ready(HttpClient client, string origin)
    {
        try
        {
            using var reply = await client.GetAsync(origin + "/probe");
            return reply.IsSuccessStatusCode;
        }
        catch (Exception error) when (error is HttpRequestException or OperationCanceledException) { return false; }
    }

    private static void ApplyModelConfig(ProcessStartInfo ui)
    {
        var path = Environment.GetEnvironmentVariable("VOM_SUPPORT_CONFIG");
        if (string.IsNullOrWhiteSpace(path) || !File.Exists(path))
            return;
        using var config = JsonDocument.Parse(File.ReadAllBytes(path));
        if (!config.RootElement.TryGetProperty("Support", out var support) || !support.TryGetProperty("Model", out var model))
            return;
        foreach (var (field, key) in new[] { ("BaseUrl", "VOM_AGENT_API_URL"),
            ("Name", "VOM_AGENT_MODEL"), ("ApiKey", "VOM_AGENT_API_KEY") })
            if (model.TryGetProperty(field, out var value) && value.ValueKind == JsonValueKind.String)
                ui.Environment[key] = value.GetString();
    }

    private static string? FindWorkspace(string appRoot)
    {
        // 沿用旧版的环境变量规则，找回解压目录在工作区之外时使用过的运行档案。
        var selected = Environment.GetEnvironmentVariable("VOM_PROJECT_ROOT");
        if (!string.IsNullOrWhiteSpace(selected) && Directory.Exists(Path.Combine(selected, "PoooMu_Server")))
            return Path.GetFullPath(selected);
        for (var current = new DirectoryInfo(appRoot); current is not null; current = current.Parent)
            if (Directory.Exists(Path.Combine(current.FullName, "PoooMu_C", "Client.Main")) &&
                Directory.Exists(Path.Combine(current.FullName, "PoooMu_Server", "src", "GameLogic")))
                return current.FullName;
        return null;
    }

    private static bool HasRuntime(string root) => File.Exists(Path.Combine(root, "group-bindings.json")) ||
        File.Exists(Path.Combine(root, "model-settings.json")) || Directory.Exists(Path.Combine(root, "state-5208"));
}
