using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace VoMSupport;

internal sealed record PeerQuestion(string Question, string[] Aliases, string Answer, string Basis);
internal sealed record KnowledgeHint(string Question, string Answer, string Basis);
internal sealed record KnowledgePoint(string Key, string Question, string Answer,
    ResearchEvidence[] Evidence, string[] SeenConversations);

internal sealed class ResearchKnowledge(string catalog, string dataDirectory, SourceResearch research)
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private static readonly Regex Space = new("[^\\p{L}\\p{N}]", RegexOptions.CultureInvariant);
    private static readonly Regex Person = new(
        @"1[3-9]\d{9}|\d{17}[0-9Xx]|密码|验证码|订单号|身份证",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
    private readonly string learnedPath = Path.Combine(dataDirectory, "learned-knowledge.json");
    private PeerQuestion[] questions = [];
    private DateTime? lastCatalogWrite;
    private Dictionary<string, KnowledgePoint>? points;

    public KnowledgeHint[] Lookup(string query)
    {
        ReadCatalog();
        var peer = questions.Select(row => (
                Hint: new KnowledgeHint(row.Question, row.Answer, "同事问答 · " + row.Basis),
                Score: row.Aliases.Prepend(row.Question).Select(x => Match(query, x)).Max()))
            .Where(x => x.Score >= .24);
        var learned = Points.Values.Where(x => x.SeenConversations.Length >= 3 &&
                Match(query, x.Question) >= .24 && x.Evidence.All(research.StillCurrent))
            .Select(x => (Hint: new KnowledgeHint(x.Question, x.Answer,
                "已沉淀 · " + string.Join("、", x.Evidence.Select(e => $"{e.File}:{e.Line}"))),
                Score: Match(query, x.Question)));
        return peer.Concat(learned).OrderByDescending(x => x.Score).Take(4).Select(x => x.Hint).ToArray();
    }

    public bool Observe(string thread, string question, string answer, ResearchEvidence[] citations)
    {
        var key = Normalize(question);
        if (key.Length is < 5 or > 110 || answer.Length is < 6 or > 650 || Person.IsMatch(question + answer) ||
            citations.Length == 0 || !citations.Any(IsImplementation) || !citations.All(research.StillCurrent))
            return false;

        var seen = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(thread)))[..20];
        Points.TryGetValue(key, out var prior);
        // 重复是不同会话得到相符的设定。补一句或重复跑同一条消息不会增加次数。
        var agreeing = prior is not null && prior.Evidence.All(research.StillCurrent) &&
            Match(prior.Answer, answer) >= .72;
        if (agreeing && prior!.SeenConversations.Contains(seen))
            return prior.SeenConversations.Length >= 3;
        var occurrences = agreeing ? prior!.SeenConversations.Append(seen).Take(3).ToArray() : [seen];
        var next = new Dictionary<string, KnowledgePoint>(Points)
        {
            [key] = new(key, question, answer, citations, occurrences)
        };
        Directory.CreateDirectory(dataDirectory);
        File.WriteAllBytes(learnedPath + ".tmp", JsonSerializer.SerializeToUtf8Bytes(next, Json));
        File.Move(learnedPath + ".tmp", learnedPath, overwrite: true);
        points = next;
        return occurrences.Length >= 3;
    }

    private Dictionary<string, KnowledgePoint> Points => points ??= File.Exists(learnedPath)
        ? JsonSerializer.Deserialize<Dictionary<string, KnowledgePoint>>(File.ReadAllBytes(learnedPath), Json)
            ?? new()
        : new();

    private void ReadCatalog()
    {
        if (catalog.Length == 0 || !File.Exists(catalog))
        {
            questions = [];
            return;
        }
        var stamp = File.GetLastWriteTimeUtc(catalog);
        if (lastCatalogWrite == stamp)
            return;
        try
        {
            questions = JsonSerializer.Deserialize<PeerQuestion[]>(File.ReadAllBytes(catalog), Json) ?? [];
            lastCatalogWrite = stamp;
        }
        catch (IOException) { /* 同事资料热更新时沿用上一份成功读取的知识候选。 */ }
        catch (JsonException) { /* 等待下一份完整导出。 */ }
    }

    private static bool IsImplementation(ResearchEvidence item) =>
        item.File.StartsWith("PoooMu_Server/", StringComparison.OrdinalIgnoreCase) ||
        item.File.StartsWith("GameConfig/", StringComparison.OrdinalIgnoreCase) ||
        item.File.StartsWith("Shared/", StringComparison.OrdinalIgnoreCase);

    private static string Normalize(string text) => Space.Replace(text.ToLowerInvariant(), "");

    private static double Match(string left, string right)
    {
        left = Normalize(left);
        right = Normalize(right);
        if (left.Length < 2 || right.Length < 2) return 0;
        if (left == right) return 1;
        if (right.Length >= 4 && left.Contains(right, StringComparison.Ordinal)) return .86;
        var a = Enumerable.Range(0, left.Length - 1).Select(i => left.Substring(i, 2)).ToHashSet();
        var b = Enumerable.Range(0, right.Length - 1).Select(i => right.Substring(i, 2)).ToHashSet();
        return 2.0 * a.Intersect(b).Count() / (a.Count + b.Count);
    }
}
