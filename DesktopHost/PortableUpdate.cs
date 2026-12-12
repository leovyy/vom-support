using System.Diagnostics;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;

internal sealed class PortableUpdate(string app, string runtime)
{
    internal const string Repository = "leovyy/vom-support";
    internal const string Asset = "VoMSupport-Windows-x64.zip";
    private const string Launcher = "魔之谷客服.exe";
    private const string Manifest = "release.json";
    private static readonly Regex Stable = new(@"^v?(\d+)\.(\d+)\.(\d+)$", RegexOptions.CultureInvariant);
    private readonly string cache = Path.Combine(runtime, "updates");
    private string Package => Path.Combine(cache, "pending.zip");
    private string Metadata => Path.Combine(cache, "pending.json");
    private record Pending(string Tag, string Digest, long Size);

    internal static Version? ParseVersion(string tag) => Stable.IsMatch(tag) &&
        Version.TryParse(tag.TrimStart('v'), out var parsed) ? parsed : null;

    private static Version? Current(string root)
    {
        if (!File.Exists(Path.Combine(root, Manifest))) return null;
        using var file = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(root, Manifest)));
        return file.RootElement.GetProperty("repository").GetString() == Repository
            ? ParseVersion(file.RootElement.GetProperty("version").GetString() ?? "") : null;
    }

    internal async Task Watch(CancellationToken cancellation)
    {
        var version = Current(app);
        if (version is null) return;
        Directory.CreateDirectory(cache);
        using var http = new HttpClient { Timeout = TimeSpan.FromMinutes(2) };
        http.DefaultRequestHeaders.UserAgent.ParseAdd("VoMSupport/" + version);
        var next = DateTimeOffset.MinValue;
        while (!cancellation.IsCancellationRequested)
        {
            var request = Path.Combine(cache, "check.request");
            if (DateTimeOffset.UtcNow >= next || File.Exists(request))
            {
                File.Delete(request);
                next = DateTimeOffset.UtcNow.AddHours(6);
                try { await Check(http, version, cancellation); }
                catch (Exception error) when (error is IOException or HttpRequestException or JsonException or
                    InvalidOperationException or UnauthorizedAccessException or TaskCanceledException or KeyNotFoundException)
                {
                    if (!cancellation.IsCancellationRequested)
                        Status(version, "检查失败，后台稍后重试");
                }
            }
            await Task.Delay(TimeSpan.FromSeconds(2), cancellation);
        }
    }

    private async Task Check(HttpClient http, Version local, CancellationToken cancellation)
    {
        using var reply = await http.GetAsync($"https://api.github.com/repos/{Repository}/releases/latest", cancellation);
        if (reply.StatusCode == System.Net.HttpStatusCode.NotFound)
        {
            Status(local, "尚无正式发布");
            return;
        }
        reply.EnsureSuccessStatusCode();
        using var json = JsonDocument.Parse(await reply.Content.ReadAsByteArrayAsync(cancellation));
        var release = json.RootElement;
        var tag = release.GetProperty("tag_name").GetString() ?? "";
        var remote = ParseVersion(tag);
        if (remote is null || remote <= local || release.GetProperty("draft").GetBoolean() ||
            release.GetProperty("prerelease").GetBoolean())
        {
            Status(local, "已是最新正式版");
            return;
        }
        var asset = release.GetProperty("assets").EnumerateArray().FirstOrDefault(x =>
            x.GetProperty("name").GetString() == Asset && x.GetProperty("state").GetString() == "uploaded");
        var url = $"https://github.com/{Repository}/releases/download/{tag}/{Asset}";
        if (asset.ValueKind == JsonValueKind.Undefined || asset.GetProperty("browser_download_url").GetString() != url)
            throw new InvalidDataException("正式版本缺少 Windows x64 更新包。");
        var digest = asset.GetProperty("digest").GetString() ?? "";
        var size = asset.GetProperty("size").GetInt64();
        if (!Regex.IsMatch(digest, @"^sha256:[a-f0-9]{64}$") || size is <= 0 or > 700_000_000)
            throw new InvalidDataException("更新包大小或 SHA-256 无效。");
        var pending = new Pending(tag, digest[7..], size);
        if (ReadPending() != pending || !Verify(Package, pending))
        {
            Status(local, $"正在下载 {tag}");
            var temporary = Package + ".partial";
            try
            {
                using var download = await http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead, cancellation);
                download.EnsureSuccessStatusCode();
                await using var input = await download.Content.ReadAsStreamAsync(cancellation);
                await using (var output = File.Create(temporary))
                {
                    var buffer = new byte[128 * 1024];
                    long length = 0;
                    int count;
                    using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
                    deadline.CancelAfter(TimeSpan.FromMinutes(12));
                    while ((count = await input.ReadAsync(buffer, deadline.Token)) != 0)
                    {
                        length += count;
                        if (length > size) throw new InvalidDataException("更新包超出发布大小。");
                        await output.WriteAsync(buffer.AsMemory(0, count), deadline.Token);
                    }
                }
                if (!Verify(temporary, pending)) throw new InvalidDataException("更新包校验失败。");
                File.Move(temporary, Package, true);
                Write(Metadata, JsonSerializer.Serialize(pending));
            }
            finally { File.Delete(temporary); }
        }
        Status(local, $"{tag} 已下载，退出时自动应用", tag);
    }

    private Pending? ReadPending() => File.Exists(Metadata)
        ? JsonSerializer.Deserialize<Pending>(File.ReadAllBytes(Metadata)) : null;

    private static bool Verify(string file, Pending item)
    {
        if (!File.Exists(file) || new FileInfo(file).Length != item.Size) return false;
        using var stream = File.OpenRead(file);
        return Convert.ToHexString(SHA256.HashData(stream)).Equals(item.Digest, StringComparison.OrdinalIgnoreCase);
    }

    private void Status(Version version, string message, string ready = "") =>
        Write(Path.Combine(cache, "status.json"), JsonSerializer.Serialize(new { version = version.ToString(), message, ready }));

    private static void Write(string path, string content)
    {
        var temporary = path + ".tmp";
        File.WriteAllText(temporary, content);
        File.Move(temporary, path, true);
    }

    internal void Finish()
    {
        var current = Current(app);
        var pending = ReadPending();
        if (current is null || pending is null || ParseVersion(pending.Tag) is not { } next || next <= current)
            return;
        // 帮助进程在程序目录之外等待主程序退出，原目录随后才可重命名。
        var external = Path.Combine(cache, "apply-" + Environment.ProcessId + ".exe");
        File.Copy(Path.Combine(app, Launcher), external, true);
        var start = new ProcessStartInfo(external) { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = cache };
        foreach (var argument in new[] { "--apply-update", Path.TrimEndingDirectorySeparator(app), runtime,
            Environment.ProcessId.ToString(), Process.GetCurrentProcess().StartTime.ToFileTimeUtc().ToString() })
            start.ArgumentList.Add(argument);
        using var helper = Process.Start(start) ?? throw new IOException("无法启动应用更新进程。");
    }

    internal static async Task Apply(string[] args)
    {
        var (app, runtime) = (Path.GetFullPath(args[1]), Path.GetFullPath(args[2]));
        var relative = Path.GetRelativePath(app, runtime);
        if (!Path.IsPathRooted(relative) && (relative == "." || !relative.StartsWith("..\\")))
            throw new InvalidDataException("客服数据目录必须位于应用目录外。");
        var update = new PortableUpdate(app, runtime);
        var current = Current(app);
        if (current is null) return;
        try
        {
            try
            {
                using var parent = Process.GetProcessById(int.Parse(args[3]));
                if (parent.StartTime.ToFileTimeUtc() == long.Parse(args[4]))
                {
                    using var wait = new CancellationTokenSource(TimeSpan.FromSeconds(40));
                    await parent.WaitForExitAsync(wait.Token);
                }
            }
            catch (ArgumentException) { } // 父进程已正常退出。
            var item = update.ReadPending();
            if (item is null || ParseVersion(item.Tag) is not { } next || next <= current || !Verify(update.Package, item))
                return;
            var stage = app + ".update-" + Guid.NewGuid().ToString("N");
            var previous = app + ".previous-" + current + "-" + Guid.NewGuid().ToString("N")[..8];
            Directory.CreateDirectory(stage);
            try
            {
                using (var zip = ZipFile.OpenRead(update.Package))
                {
                    if (zip.Entries.Sum(x => x.Length) > 1_700_000_000) throw new InvalidDataException("解压大小超出限制。");
                    zip.ExtractToDirectory(stage);
                }
                if (Current(stage) != next || !File.Exists(Path.Combine(stage, Launcher)) ||
                    !File.Exists(Path.Combine(stage, "backend", "VoMSupport.exe")) ||
                    !(File.Exists(Path.Combine(stage, "ui", "VoMSupportFloat.exe")) ||
                      File.Exists(Path.Combine(stage, "ui", "python", "pythonw.exe")) &&
                      File.Exists(Path.Combine(stage, "ui", "floating_support.py"))))
                    throw new InvalidDataException("更新包组件或版本缺失。");
                Directory.Move(app, previous);
                try { Directory.Move(stage, app); }
                catch { Directory.Move(previous, app); throw; }
                update.Status(next, $"已更新至 {item.Tag}");
                try
                {
                    File.Delete(update.Metadata);
                    File.Delete(update.Package);
                }
                catch (IOException)
                {
                    // 更新已经生效；缓存清理失败不能反向覆盖“已更新”状态。
                }
                var restart = Path.Combine(update.cache, "restart.request");
                if (File.Exists(restart))
                {
                    File.Delete(restart);
                    using var launched = Process.Start(new ProcessStartInfo(Path.Combine(app, Launcher))
                        { WorkingDirectory = app, UseShellExecute = false, CreateNoWindow = true });
                }
            }
            finally { if (Directory.Exists(stage)) Directory.Delete(stage, true); }
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidOperationException or
            JsonException or OperationCanceledException)
        {
            update.Status(Current(app) ?? current, "更新失败，已保留现有版本");
        }
    }
}
