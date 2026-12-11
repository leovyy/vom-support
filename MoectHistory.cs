using System.Globalization;
using System.Text;
using System.Text.Json;

namespace VoMSupport;

internal sealed record MoectHistoryOptions(string Directory = "", string Session = "")
{
    public bool Enabled => Directory.Length > 0 && Session.EndsWith("@chatroom", StringComparison.Ordinal);
}

internal sealed class MoectHistoryWorker(SupportOptions options, SupportStore store, ILogger<MoectHistoryWorker> log)
    : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken stop)
    {
        var config = options.MoectHistory;
        if (!config.Enabled)
            return;

        var root = Path.GetFullPath(config.Directory);
        var scanned = new Dictionary<string, (DateTime Written, long Size)>(StringComparer.OrdinalIgnoreCase);
        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(3));
        do
        {
            try
            {
                if (Directory.Exists(root))
                {
                    var files = new DirectoryInfo(root).EnumerateFiles("*.jsonl", new EnumerationOptions
                    {
                        RecurseSubdirectories = true,
                        AttributesToSkip = FileAttributes.ReparsePoint
                    });
                    foreach (var file in files)
                    {
                        stop.ThrowIfCancellationRequested();
                        var stamp = (file.LastWriteTimeUtc, file.Length);
                        if (stamp.LastWriteTimeUtc > DateTime.UtcNow.AddSeconds(-2) ||
                            (scanned.TryGetValue(file.FullName, out var previous) && previous == stamp))
                            continue;
                        try
                        {
                            // 分析完整文件后再入库。同一文件重放和重叠导出均按稳定消息 ID 合并。
                            var rows = ReadExport(file.FullName, config.Session, stop);
                            if (rows is not null)
                                store.SaveMoectHistory(config.Session, rows);
                            scanned[file.FullName] = stamp;
                        }
                        catch (IOException)
                        {
                            // 一个文件尚在写入时，仍可继续导入同目录的其他完整导出。
                        }
                        catch (Exception error) when (error is JsonException or InvalidDataException or
                            InvalidOperationException or ArgumentOutOfRangeException or DecoderFallbackException)
                        {
                            log.LogWarning("跳过无法核验的 Moect 导出，错误类型 {Type}。", error.GetType().Name);
                            scanned[file.FullName] = stamp;
                        }
                    }
                }
            }
            catch (IOException)
            {
                // 导出程序尚未关闭文件或目录短暂变动，下一轮重新检查。
            }
        }
        while (await timer.WaitForNextTickAsync(stop));
    }

    internal static List<ChatEvent>? ReadExport(string path, string room, CancellationToken stop)
    {
        using var file = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        if (file.Length == 0)
            return null;
        file.Seek(-1, SeekOrigin.End);
        if (file.ReadByte() != '\n')
            throw new InvalidDataException("Moect 导出尚未写完。");
        file.Position = 0;
        using var reader = new StreamReader(file, new UTF8Encoding(false, true));
        using var header = JsonDocument.Parse(reader.ReadLine() ?? "{}");
        if (!header.RootElement.TryGetProperty("metadata", out var meta) ||
            Text(meta, "application") != "Moect" || Text(meta, "version") != "1.4.0" ||
            Text(meta, "session") != room || !meta.TryGetProperty("demo", out var demo) ||
            demo.ValueKind != JsonValueKind.False)
            return null;

        var rows = new List<ChatEvent>();
        while (reader.ReadLine() is { } line)
        {
            stop.ThrowIfCancellationRequested();
            using var document = JsonDocument.Parse(line);
            var row = document.RootElement;
            if (Text(row, "session") != room)
                throw new InvalidDataException("Moect 导出混入其他会话。");
            var kind = Text(row, "kind");
            var player = Text(row, "sender_wxid");
            var body = Text(row, "text");
            if (kind is not ("text" or "quote") || player.Length == 0 || string.IsNullOrWhiteSpace(body))
                continue;
            if (!row.TryGetProperty("create_time", out var time) || time.ValueKind != JsonValueKind.Number ||
                !time.TryGetInt64(out var seconds) || seconds <= 0 ||
                !row.TryGetProperty("is_sender", out var own) || own.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
                throw new InvalidDataException("Moect 文本记录缺少时间或发送方向。");

            // 保留服务端 ID 的原始精度，缺失时才使用分片和本地行号。
            var serverId = Text(row, "server_id");
            string id;
            if (long.TryParse(serverId, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var number) && number != 0)
                id = $"moect:{room}:s:{serverId}";
            else
            {
                var shard = Text(row, "shard");
                if (shard.Length == 0 || !row.TryGetProperty("local_id", out var local) ||
                    local.ValueKind != JsonValueKind.Number || !local.TryGetInt64(out var localId))
                    throw new InvalidDataException("Moect 文本记录缺少稳定的消息 ID。");
                id = $"moect:{room}:l:{shard}:{localId}";
            }
            rows.Add(new ChatEvent(id, room, "", player, body, DateTimeOffset.FromUnixTimeSeconds(seconds),
                Incoming: own.ValueKind == JsonValueKind.False, Kind: kind));
        }
        return rows;
    }

    private static string Text(JsonElement node, string name) =>
        node.ValueKind == JsonValueKind.Object && node.TryGetProperty(name, out var value) &&
        value.ValueKind == JsonValueKind.String ? value.GetString() ?? "" : "";
}
