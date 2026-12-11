using System.Text.Json;

namespace VoMSupport;

internal sealed record ProjectSelection(string? Root = null);
internal sealed record ProjectStatus(string Root, bool Ready, bool ReproductionAvailable, string Message);

internal sealed class ProjectWorkspace
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private readonly object gate = new();
    private readonly string settingsPath;
    private string root;

    public ProjectWorkspace(SupportOptions options, IWebHostEnvironment environment)
    {
        settingsPath = options.Desktop.ProjectSettings;
        // 独立应用传入本机偏好文件；旧服务脚本仍能从原有内容入口识别项目。
        var inferred = Path.GetFullPath(Path.Combine(environment.ContentRootPath, "../.."));
        root = ReadSaved() ?? Normalize(options.Desktop.ProjectRoot) ??
            (settingsPath.Length == 0 && IsWorkspace(inferred) ? inferred : "");
    }

    public string? ActiveRoot
    {
        get
        {
            var selected = Volatile.Read(ref root);
            return IsWorkspace(selected) ? selected : null;
        }
    }

    public ProjectStatus Describe()
    {
        var selected = Volatile.Read(ref root);
        if (!IsWorkspace(selected))
            return new(selected, false, false, selected.Length == 0
                ? "请选择包含游戏客户端和服务端源码的根目录。" : "已保存的项目目录暂不可用，请重新选择。");
        var bridge = File.Exists(Path.Combine(selected, "tools", "Start-AgentBridge.ps1"));
        return new(selected, true, bridge, bridge ? "源码目录已连接，找到项目实测入口。" : "源码目录已连接，项目实测入口暂未准备。");
    }

    public ProjectStatus Save(string input)
    {
        var selected = Normalize(input);
        if (selected is null || !IsWorkspace(selected))
            throw new ArgumentException("请选择游戏源码根目录。");
        if (settingsPath.Length == 0)
            throw new IOException("本机项目设置目录未配置。");

        lock (gate)
        {
            // 只在本机客服数据目录写入偏好，选中的源码目录只读。
            Directory.CreateDirectory(Path.GetDirectoryName(settingsPath)!);
            var temporary = settingsPath + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try
            {
                File.WriteAllBytes(temporary, JsonSerializer.SerializeToUtf8Bytes(new ProjectSelection(selected), Json));
                File.Move(temporary, settingsPath, overwrite: true);
                Volatile.Write(ref root, selected);
            }
            finally { File.Delete(temporary); }
            return Describe();
        }
    }

    private string? ReadSaved()
    {
        if (settingsPath.Length == 0 || !File.Exists(settingsPath))
            return null;
        try { return Normalize(JsonSerializer.Deserialize<ProjectSelection>(File.ReadAllBytes(settingsPath), Json)?.Root); }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException) { return null; }
    }

    private static string? Normalize(string? value)
    {
        value = value?.Trim();
        if (string.IsNullOrEmpty(value) || value.Length > 2048 || !Path.IsPathFullyQualified(value))
            return null;
        try { return Path.TrimEndingDirectorySeparator(Path.GetFullPath(value)); }
        catch (ArgumentException) { return null; }
    }

    private static bool IsWorkspace(string value) => value.Length > 0 &&
        Directory.Exists(Path.Combine(value, "PoooMu_C", "Client.Main")) &&
        Directory.Exists(Path.Combine(value, "PoooMu_Server", "src", "GameLogic"));
}
