using System.Security.Cryptography;
using System.Text;
using SKIT.FlurlHttpClient.Wechat.Work.ExtendedSDK.Finance;
using SKIT.FlurlHttpClient.Wechat.Work.ExtendedSDK.Finance.Models;
using SKIT.FlurlHttpClient.Wechat.Work.ExtendedSDK.Finance.Settings;

namespace VoMSupport;

internal sealed class ArchiveHealth
{
    public string State { get; set; } = "等待启动";
    public DateTimeOffset? LastSuccessfulPoll { get; set; }
}

internal sealed record ArchiveRecord(string Id, string Room, string From, string[] To, string Kind, string Text,
    DateTimeOffset At, string Action);

internal static class ArchiveFilter
{
    public static bool IsPlayer(string id) => id.StartsWith("wm", StringComparison.Ordinal) ||
        id.StartsWith("wo", StringComparison.Ordinal);

    public static string Fingerprint(string marker) => Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(marker)));

    public static GroupProbe? Match(ArchiveRecord message, ArchiveOptions settings, DateTimeOffset probeStart)
    {
        // 真实读群凭证必须来自目标群内的玩家新消息，私聊或客服自己的消息不能充当证据。
        return settings.ProbeText.Length > 0 && message is { Action: "send", Kind: "text" } &&
               message.Room.Length > 0 && IsPlayer(message.From) && message.At >= probeStart &&
               message.Text.Trim() == settings.ProbeText
            ? new(message.Room, message.At, Fingerprint(settings.ProbeText))
            : null;
    }

    public static string GroupName(string room, ArchiveOptions settings, GroupProbe? probe)
    {
        if (settings.Groups.TryGetValue(room, out var name))
            return name;
        if (settings.MonitorMatchedGroup && probe?.Room == room &&
            probe.MarkerHash == Fingerprint(settings.ProbeText))
            return "已验证玩家群";
        return "";
    }

    public static ChatEvent? Normalize(ArchiveRecord row, ArchiveOptions settings, GroupProbe? probe)
    {
        if (settings.ProbeOnly || row.Action != "send" || row.Id.Length == 0 ||
            (settings.ProbeText.Length > 0 && row.Text.Trim() == settings.ProbeText) ||
            row.Kind is not ("text" or "image" or "voice" or "video" or "file" or "chatrecord"))
            return null;

        var content = row.Kind == "text" ? row.Text.Trim() : $"[玩家或客服发送了附件：{row.Kind}，请在原会话核对]";
        if (content.Length == 0)
            return null;
        content = content[..Math.Min(content.Length, 2000)];
        var incoming = IsPlayer(row.From);

        if (row.Room.Length > 0)
            return GroupName(row.Room, settings, probe).Length == 0
                ? null : new(row.Id, row.Room, "", row.From, content, row.At, incoming, row.Kind);

        // 单聊按“客服与玩家”二元组绑定，两个客服即使服务同一玩家也各自读取自己的会话。
        var staff = incoming
            ? row.To.FirstOrDefault(x => settings.Staff.Contains(x, StringComparer.Ordinal))
            : settings.Staff.FirstOrDefault(x => x == row.From);
        var player = incoming ? row.From : row.To.FirstOrDefault(IsPlayer);
        return staff is null || player is null
            ? null : new(row.Id, "", staff, player, content, row.At, incoming, row.Kind);
    }
}

internal sealed class ArchiveWorker(SupportOptions options, SupportStore store, ArchiveHealth health,
    ILogger<ArchiveWorker> log) : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken stop)
    {
        var settings = options.Archive;
        if (!settings.Enabled)
        {
            health.State = "会话存档未接入";
            return;
        }

        if (options.WeCom.CorpId.Length == 0 || settings.Secret.Length == 0 ||
            settings.PrivateKeyFiles.Count == 0 || (settings.ProbeOnly && settings.ProbeText.Length < 8))
        {
            health.State = "缺少会话存档配置";
            return;
        }

        WechatWorkFinanceClient client;
        try
        {
            var manager = new InMemoryEncryptionKeyManager();
            foreach (var (version, privateKeyFile) in settings.PrivateKeyFiles)
                manager.AddEntry(new EncryptionKeyEntry(version, File.ReadAllText(privateKeyFile)));
            client = new(new WechatWorkFinanceClientOptions
            {
                CorpId = options.WeCom.CorpId, SecretKey = settings.Secret, EncryptionKeyManager = manager
            });
        }
        catch (Exception e)
        {
            health.State = "无法初始化存档 SDK 或私钥";
            log.LogWarning("存档初始化失败，错误类型 {Type}", e.GetType().Name);
            return;
        }

        var probeStart = settings.ProbeStartUtc ?? DateTimeOffset.UtcNow;
        while (!stop.IsCancellationRequested)
        {
            try
            {
                var data = store.Read();
                var result = await client.ExecuteGetChatRecordsAsync(new GetChatRecordsRequest
                {
                    LastSequence = data.Sequence,
                    Limit = 100
                }, stop);
                if (!result.IsSuccessful())
                    throw new ArchiveException($"拉取失败（SDK {result.ReturnCode}，企微 {result.ErrorCode}）");

                var sequence = data.Sequence;
                var probe = data.Probe;
                var matches = new List<ChatEvent>();
                var revoked = new List<string>();
                foreach (var record in result.RecordList.OrderBy(x => x.Sequence))
                {
                    if (record.Sequence <= sequence)
                        continue;
                    var item = await client.ExecuteDecryptChatRecordAsync(new DecryptChatRecordRequest
                    {
                        PublicKeyVersion = record.PublicKeyVersion,
                        EncryptedRandomKey = record.EncryptedRandomKey,
                        EncryptedChatMessage = record.EncryptedChatMessage
                    }, stop);
                    if (!item.IsSuccessful())
                        throw new ArchiveException($"解密失败（SDK {item.ReturnCode}，请核对公钥版本）");
                    var raw = new ArchiveRecord(item.MessageId ?? "", item.RoomId ?? "", item.FromUserId ?? "",
                        item.ToUserIdList ?? [], item.MessageType ?? "", item.MessageContentAsText?.Content ?? "",
                        DateTimeOffset.FromUnixTimeMilliseconds(item.MessageTimestampMilli), item.Action ?? "");
                    probe = ArchiveFilter.Match(raw, settings, probeStart) ?? probe;
                    if (ArchiveFilter.Normalize(raw, settings, probe) is { } message)
                        matches.Add(message);
                    if (item.MessageContentAsRevoke?.PreviousMessageId is { Length: > 0 } revokedId)
                        revoked.Add(revokedId);
                    sequence = record.Sequence;
                }
                store.SaveArchive(sequence, probe == data.Probe ? null : probe, matches, revoked);
                health.LastSuccessfulPoll = DateTimeOffset.UtcNow;
                var verified = probe?.MarkerHash == ArchiveFilter.Fingerprint(settings.ProbeText);
                health.State = settings.ProbeOnly
                    ? (verified ? "已收到现有群玩家测试消息" : "等待现有群玩家测试消息")
                    : "正在同步授权会话";
            }
            catch (OperationCanceledException) when (stop.IsCancellationRequested)
            {
                break;
            }
            catch (Exception e)
            {
                health.State = e is ArchiveException ? e.Message : "存档 SDK 无法读取，检查本机原生库和网络";
                log.LogWarning("存档处理失败，错误类型 {Type}", e.GetType().Name);
            }
            await Task.Delay(TimeSpan.FromSeconds(5), stop);
        }
    }

    private sealed class ArchiveException(string message) : Exception(message);
}
