using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Text;
using System.Text.Json;

[SupportedOSPlatform("windows")]
internal static class DesktopInstance
{
    internal const string MutexName = @"Local\VoM.Support.Agent";
    internal const string ShowName = MutexName + ".Show";
    internal const string DisplayedName = MutexName + ".Displayed";
    private const string Launcher = "魔之谷客服";
    private const string OrbTitle = "魔之谷客服悬浮球";
    private const uint CloseWindow = 0x0010;
    internal enum OpenResult { Acquired, Revealed, Unavailable }

    internal static bool Acquire(Mutex mutex, int milliseconds)
    {
        try { return mutex.WaitOne(milliseconds); }
        catch (AbandonedMutexException) { return true; }
    }

    internal static OpenResult Reopen(Mutex mutex, out string? previousApp)
    {
        previousApp = null;
        // 允许正在启动的主实例先建好事件，再唤醒它并等待窗口实际显示。
        for (var attempt = 0; attempt < 16; attempt++)
        {
            if (EventWaitHandle.TryOpenExisting(ShowName, out var show))
            {
                using (show)
                {
                    if (EventWaitHandle.TryOpenExisting(DisplayedName, out var displayed))
                    {
                        using (displayed)
                        {
                            displayed.Reset();
                            show.Set();
                            if (displayed.WaitOne(TimeSpan.FromSeconds(10)))
                                return OpenResult.Revealed;
                            return Acquire(mutex, 0) ? OpenResult.Acquired : OpenResult.Unavailable;
                        }
                    }
                }
            }
            if (Acquire(mutex, 125))
                return OpenResult.Acquired;
        }

        // 旧版没有唤回事件。只向经验证的旧版悬浮球发送正常关闭消息，让其保存群绑定。
        using var legacy = FindHost(directory: null, closeLegacyOrb: true, out var legacyDirectory);
        if (legacy is null)
            return OpenResult.Unavailable;
        if (!Acquire(mutex, 25000))
            return OpenResult.Unavailable;
        previousApp = legacyDirectory;
        return OpenResult.Acquired;
    }

    internal static int PrepareInstall(string destination)
    {
        // 安装时只退出正在使用所选目录的程序。另一目录的实例交给正常打开流程处理。
        using var host = FindHost(destination, closeLegacyOrb: false, out var directory);
        if (host is null)
            return 0;
        for (var attempt = 0; attempt < 20; attempt++)
        {
            if (host.HasExited)
                return 0;
            if (CloseOrb(directory!))
                break;
            Thread.Sleep(200);
        }
        return host.WaitForExit(28000) ? 0 : 2;
    }

    private static Process? FindHost(string? directory, bool closeLegacyOrb, out string? appDirectory)
    {
        appDirectory = null;
        var expected = directory is null ? null : Path.TrimEndingDirectorySeparator(Path.GetFullPath(directory));
        using var current = Process.GetCurrentProcess();
        foreach (var process in Process.GetProcessesByName(Launcher))
        {
            try
            {
                if (process.Id == current.Id || process.SessionId != current.SessionId)
                    continue;
                var path = process.MainModule?.FileName;
                if (path is null || !string.Equals(Path.GetFileName(path), Launcher + ".exe", StringComparison.OrdinalIgnoreCase))
                    continue;
                var folder = Path.GetDirectoryName(path)!;
                if (expected is not null && !string.Equals(folder, expected, StringComparison.OrdinalIgnoreCase))
                    continue;
                using var release = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(folder, "release.json")));
                if (!release.RootElement.TryGetProperty("repository", out var repository) || repository.GetString() != "leovyy/vom-support")
                    continue;
                // 同一登录会话可有其他桌面。必须找到当前桌面上、属于该旧版目录的窗口。
                if (closeLegacyOrb && (!release.RootElement.TryGetProperty("version", out var value) ||
                    !Version.TryParse(value.GetString(), out var version) || version >= new Version(1, 0, 2) || !CloseOrb(folder)))
                    continue;
                appDirectory = folder;
                return process;
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or
                System.ComponentModel.Win32Exception or InvalidOperationException or JsonException) { }
            finally { if (appDirectory is null) process.Dispose(); }
        }
        return null;
    }

    private static bool CloseOrb(string folder)
    {
        var sent = false;
        EnumWindows((window, _) =>
        {
            var title = new StringBuilder(64);
            GetWindowText(window, title, title.Capacity);
            if (!string.Equals(title.ToString(), OrbTitle, StringComparison.Ordinal))
                return true;
            GetWindowThreadProcessId(window, out var id);
            try
            {
                using var process = Process.GetProcessById((int)id);
                var path = process.MainModule?.FileName;
                if (string.Equals(path, Path.Combine(folder, "ui", "python", "pythonw.exe"), StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(path, Path.Combine(folder, "ui", "VoMSupportFloat.exe"), StringComparison.OrdinalIgnoreCase))
                    sent = PostMessage(window, CloseWindow, IntPtr.Zero, IntPtr.Zero);
            }
            catch (Exception error) when (error is ArgumentException or InvalidOperationException or System.ComponentModel.Win32Exception) { }
            return !sent;
        }, IntPtr.Zero);
        return sent;
    }

    private delegate bool WindowCallback(IntPtr window, IntPtr context);

    [DllImport("user32.dll")]
    private static extern bool EnumWindows(WindowCallback callback, IntPtr context);

    [DllImport("user32.dll", EntryPoint = "GetWindowTextW", CharSet = CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr window, StringBuilder text, int count);

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);

    [DllImport("user32.dll", EntryPoint = "PostMessageW")]
    private static extern bool PostMessage(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);
}
