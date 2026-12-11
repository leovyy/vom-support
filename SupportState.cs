using System.Text.Json;

namespace VoMSupport;

internal sealed class SupportOptions
{
    public bool Demo { get; init; }
    public string DataDirectory { get; init; } = "";
    public string PublicOrigin { get; init; } = "";
    public WeComOptions WeCom { get; init; } = new();
    public ArchiveOptions Archive { get; init; } = new();
    public MoectHistoryOptions MoectHistory { get; init; } = new();
    public DesktopSupportOptions Desktop { get; init; } = new();
    public ModelOptions Model { get; init; } = new();
    public KnowledgeOptions Knowledge { get; init; } = new();
}

internal sealed class WeComOptions
{
    public string CorpId { get; init; } = "";
    public string AgentId { get; init; } = "";
    public string AppSecret { get; init; } = "";
    public string[] Staff { get; init; } = [];
    public string[] Technicians { get; init; } = [];
    public bool Enabled => CorpId.Length > 0 && AgentId.Length > 0 && AppSecret.Length > 0;
}

internal sealed class ArchiveOptions
{
    public bool Enabled { get; init; }
    public bool ProbeOnly { get; init; } = true;
    public string Secret { get; init; } = "";
    public string ProbeText { get; init; } = "";
    public bool MonitorMatchedGroup { get; init; }
    public DateTimeOffset? ProbeStartUtc { get; init; }
    public Dictionary<int, string> PrivateKeyFiles { get; init; } = [];
    public Dictionary<string, string> Groups { get; init; } = [];
    public string[] Staff { get; init; } = [];
}

internal sealed record ModelOptions(string BaseUrl = "", string ApiKey = "", string Name = "", bool JsonMode = true)
{
    public bool Enabled => BaseUrl.Length > 0 && Name.Length > 0;
}

internal sealed record KnowledgeOptions(string BaseUrl = "", string ApiKey = "", string[]? BaseIds = null);

internal sealed record ChatEvent(string Id, string Room, string Staff, string Player, string Text,
    DateTimeOffset At, bool Incoming, string Kind = "text")
{
    public bool IsGroup => Room.Length > 0;
    public string Thread => IsGroup ? $"g|{Room}|{Player}" : $"p|{Staff}|{Player}";
}

internal sealed record GroupProbe(string Room, DateTimeOffset At, string MarkerHash);
internal sealed record SourceNote(string Title, string Excerpt, string Basis);
internal sealed record ReplyDraft(string Source, string Kind, string Reply, string Note, string BugSummary,
    string[] Missing, SourceNote[] Evidence);
internal sealed record BugTicket(string Number, string Source, string Channel, string Title, string Details,
    string Reviewer, DateTimeOffset CreatedAt, string Status, string Resolution = "", string PlayerEvidence = "");
internal sealed record SupportData(ulong Sequence, GroupProbe? Probe, ChatEvent[] Messages,
    Dictionary<string, ReplyDraft> Drafts, string[] Sent, BugTicket[] Bugs)
{
    public static SupportData Empty => new(0, null, [], [], [], []);
    public string[] PendingSend { get; init; } = [];
    public ChatEvent[] MoectMessages { get; init; } = [];
}

internal sealed class SupportStore : IDisposable
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private readonly object gate = new();
    private readonly string path;
    private readonly FileStream instanceLock;
    private SupportData data;

    public SupportStore(string dataDirectory)
    {
        Directory.CreateDirectory(dataDirectory);
        path = Path.Combine(dataDirectory, "state.json");
        // 持久文件一次只由一个服务进程写入，避免测试模式和常驻进程相互覆盖。
        instanceLock = new FileStream(Path.Combine(dataDirectory, "service.lock"), FileMode.OpenOrCreate,
            FileAccess.ReadWrite, FileShare.None);
        try
        {
            data = File.Exists(path)
                ? JsonSerializer.Deserialize<SupportData>(File.ReadAllBytes(path), Json)
                    ?? throw new InvalidDataException("客服数据文件为空。")
                : SupportData.Empty;
        }
        catch
        {
            instanceLock.Dispose();
            throw;
        }
    }

    public SupportData Read()
    {
        lock (gate)
            return data;
    }

    public void SaveMoectHistory(string room, IReadOnlyList<ChatEvent> events)
    {
        lock (gate)
        {
            // Moect 只提供历史上下文，独立保存以免触发未处理草稿或改变企微存档游标。
            var existingIds = data.MoectMessages.Select(x => x.Id).ToHashSet(StringComparer.Ordinal);
            var additional = events.Where(x => x.Room == room && existingIds.Add(x.Id)).ToArray();
            if (additional.Length == 0)
                return;
            var merged = data.MoectMessages.Concat(additional).OrderBy(x => x.At).ToArray();
            Save(data with { MoectMessages = merged });
        }
    }

    public void SaveArchive(ulong sequence, GroupProbe? probe, IReadOnlyList<ChatEvent> events,
        IReadOnlyList<string>? revoked = null)
    {
        lock (gate)
        {
            if (sequence < data.Sequence)
                throw new InvalidOperationException("存档游标不能回退。");
            if (sequence == data.Sequence && probe is null && events.Count == 0 && revoked is not { Count: > 0 })
                return;

            // 聊天事件和存档游标一次落盘。崩溃后重放一批也不会重复生成记录。
            var keep = data.Messages.Concat(events).DistinctBy(x => x.Id)
                .Where(x => x.At >= DateTimeOffset.UtcNow.AddDays(-7) && revoked?.Contains(x.Id) != true)
                .OrderBy(x => x.At).TakeLast(3000).ToArray();
            var ids = keep.Select(x => x.Id).ToHashSet(StringComparer.Ordinal);
            Save(data with
            {
                Sequence = sequence,
                Probe = probe ?? data.Probe,
                Messages = keep,
                Drafts = data.Drafts.Where(x => ids.Contains(x.Key)).ToDictionary(),
                Sent = data.Sent.Where(ids.Contains).ToArray(),
                PendingSend = data.PendingSend.Where(ids.Contains).ToArray()
            });
        }
    }

    public void SaveDraft(ReplyDraft draft)
    {
        lock (gate)
        {
            if (!data.Messages.Any(x => x.Id == draft.Source) || data.Drafts.ContainsKey(draft.Source))
                return;
            Save(data with { Drafts = new(data.Drafts) { [draft.Source] = draft } });
        }
    }

    public void MarkSent(string source)
    {
        lock (gate)
        {
            if (!data.Sent.Contains(source))
                Save(data with { Sent = [.. data.Sent, source], PendingSend = data.PendingSend.Where(x => x != source).ToArray() });
        }
    }

    public bool ReservePrivateSend(string source, string staff, string player)
    {
        lock (gate)
        {
            var latest = data.Messages.LastOrDefault(x => !x.IsGroup && x.Staff == staff && x.Player == player);
            if (latest is null || !latest.Incoming || latest.Id != source || data.Sent.Contains(source) ||
                data.PendingSend.Contains(source) || !data.Drafts.TryGetValue(source, out var draft) || draft.Kind == "ignore")
                return false;
            // 企微 SDK 在客服端发送。本服务先保留一次机会，未知结果需查原聊天再处理。
            Save(data with { PendingSend = [.. data.PendingSend, source] });
            return true;
        }
    }

    public void ClearPendingSend(string source)
    {
        lock (gate)
        {
            if (data.PendingSend.Contains(source))
                Save(data with { PendingSend = data.PendingSend.Where(x => x != source).ToArray() });
        }
    }

    public BugTicket ConfirmBug(ChatEvent message, string title, string details, string reviewer)
    {
        lock (gate)
        {
            // 同一条反馈重复点击或并发提交，始终返回已移交的同一单。
            var existing = data.Bugs.FirstOrDefault(x => x.Source == message.Id);
            if (existing is not null)
                return existing;
            var ticket = new BugTicket("BUG-" + (data.Bugs.Length + 1).ToString("D4"), message.Id,
                message.IsGroup ? "玩家群" : "玩家私聊", title, details, reviewer, DateTimeOffset.UtcNow, "待接手",
                PlayerEvidence: ReplyEngine.Redact(message.Text));
            Save(data with { Bugs = [.. data.Bugs, ticket] });
            return ticket;
        }
    }

    public BugTicket? UpdateBug(string number, string status, string resolution)
    {
        lock (gate)
        {
            var ticket = data.Bugs.FirstOrDefault(x => x.Number == number);
            if (ticket is null)
                return null;
            if (ticket.Status == "已处理")
                return ticket;
            ticket = ticket with { Status = status, Resolution = resolution };
            Save(data with { Bugs = data.Bugs.Select(x => x.Number == number ? ticket : x).ToArray() });
            return ticket;
        }
    }

    private void Save(SupportData next)
    {
        var temp = path + ".tmp";
        using (var file = new FileStream(temp, FileMode.Create, FileAccess.Write, FileShare.None))
        {
            JsonSerializer.Serialize(file, next, Json);
            file.Flush(flushToDisk: true);
        }
        File.Move(temp, path, overwrite: true);
        data = next;
    }

    public void Dispose() => instanceLock.Dispose();
}

internal static class ArchiveJson
{
    public static string Text(this JsonElement node, string key) =>
        node.ValueKind == JsonValueKind.Object && node.TryGetProperty(key, out var item) &&
        item.ValueKind == JsonValueKind.String ? item.GetString() ?? "" : "";

    public static JsonElement Child(this JsonElement node, string key) =>
        node.ValueKind == JsonValueKind.Object && node.TryGetProperty(key, out var item) ? item : default;

    public static IEnumerable<JsonElement> Items(this JsonElement node) =>
        node.ValueKind == JsonValueKind.Array ? node.EnumerateArray() : [];
}
