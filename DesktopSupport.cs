using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace VoMSupport;

internal sealed record DesktopSupportOptions(string Token = "", string HistoryTitle = "", string Ripgrep = "rg",
    string ProjectRoot = "", string ProjectSettings = "");
internal sealed record DesktopLine(string Text, string Sender, string? OcrAlternate = null, bool OcrUncertain = false);
internal sealed record DesktopQuestion(string Group, DesktopLine[] Lines, int? RootIndex = null,
    string? PreviousDraft = null, bool AgentResearch = false);
internal sealed record ResearchRecipeRequest(string Action, string? Id, string? Query, JsonElement Plan);

internal sealed class DesktopSupport(SupportOptions options, SupportStore store,
    IWebHostEnvironment environment, ILogger<DesktopSupport> log, DesktopReproduction reproduction, ProjectWorkspace project)
{
    private static readonly Regex UsefulWord = new(@"[\p{IsCJKUnifiedIdeographs}]{2,}|[a-zA-Z][a-zA-Z0-9_]{2,}",
        RegexOptions.CultureInvariant);
    private static readonly Regex TimerIssue = new(@"(?:(?:Buff|增益|效果).{0,12})?(?:倒计时|计时|剩余时间|持续时间).{0,22}(?:不动|没动|不刷新|没刷新|没更新|不对|卡|停|提前|不会走|不显示|有误|没显示|消失|清零|倒退)|(?:不动|停在|卡在).{0,9}(?:秒|分钟)" ,
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
    private static readonly Regex OtherPlatform = new(@"安卓|Android|iOS|苹果|手机端|移动端|MacOS",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    public bool Authorize(string supplied)
    {
        var expected = options.Desktop.Token;
        return expected.Length >= 32 && supplied.Length == expected.Length &&
            CryptographicOperations.FixedTimeEquals(Encoding.UTF8.GetBytes(supplied), Encoding.UTF8.GetBytes(expected));
    }

    public async Task<object> Prepare(DesktopQuestion input, CancellationToken stop)
    {
        var lines = input.Lines.Where(x => x is { Text.Length: > 0 and <= 700 }).TakeLast(12).ToArray();
        var current = lines.Last();
        var root = input.RootIndex is int index && index >= 0 && index < lines.Length - 1 &&
            !string.IsNullOrEmpty(current.Sender) && lines[index].Sender == current.Sender ? index : lines.Length - 1;
        var followup = root != lines.Length - 1;
        var text = ReplyEngine.Redact(lines[root].Text);
        var latest = followup ? ReplyEngine.Redact(current.Text) : "";
        var transcript = lines.Select((line, i) => new
        {
            role = i == lines.Length - 1 ? (followup ? "最新补充" : "本次问题") :
                i == root ? "原问题" :
                !string.IsNullOrEmpty(line.Sender) && line.Sender == current.Sender ? "同一玩家" : "群内上下文",
            text = ReplyEngine.Redact(line.Text),
            line.OcrUncertain,
            ocrAlternate = line.OcrAlternate is { Length: > 0 and <= 700 } alternate
                ? ReplyEngine.Redact(alternate) : null
        }).ToArray();

        // 按群标题匹配已经核对的 Moect 会话，以免把另一个群的历史带进回答。
        var history = Canonical(input.Group) == Canonical(options.Desktop.HistoryTitle) &&
            !string.IsNullOrWhiteSpace(options.Desktop.HistoryTitle)
            ? store.Read().MoectMessages.Where(x => x.Room == options.MoectHistory.Session).ToArray() : [];
        // 补充可能只有症状或条件，检索时保留原题术语，兼顾新证据。
        var terms = followup ? Terms(text).Take(5).Concat(Terms(latest)).Distinct().Take(10).ToArray() : Terms(text);
        var past = FindPast(history, terms);
        var workspace = project.ActiveRoot;
        var localArtifact = workspace is null ? "" : LocalOnlineArtifactVersion(workspace);
        var version = workspace is null ? "本机项目源码暂不可用，线上实际运行版本待核实。" : localArtifact.Length == 0
            ? "当前证据来自本地工作区，线上实际运行版本未核实。"
            : $"本机 Online/Server 包为 {localArtifact}，线上实际运行版本未核实。本地源码可能有未上线改动。";

        // 历史回答供定位和口径参考，不能代替源码或证明线上版本的规则。
        var oldAnswers = past.Select(x => new { text = ReplyEngine.Redact(x.Text),
            role = x.Incoming ? "群内旧消息" : "本账号历史回复" }).ToArray();
        var fallback = new ResearchTool("群反馈源码核对", [
            new("server", terms, []), new("client", terms, []),
            new("config", terms, []), new("records", terms, [])
        ]);
        // 桌面 Agent 可自己规划查询，跳过首轮广搜，避免问同一个问题时重复跑四个范围。
        var evidence = input.AgentResearch ? [] : await Search(fallback, stop, persist: false);
        // 合并上下文后保留 OCR 分歧，数字、专名和否定词不由答案模型擅自判定。
        var ocrAmbiguous = lines[root].OcrUncertain || followup && lines[^1].OcrUncertain;
        var playerRelease = reproduction.CurrentPlayerRelease();
        var symptom = text + " " + latest;
        // 一分钟效果或数值咨询本身不触发倒计时测试。明确报出计时异常时由应用直接跑，避免模型漏调。
        var mentionedReleases = Regex.Matches(symptom, @"\bwin-[a-z0-9-]{1,60}\b", RegexOptions.IgnoreCase);
        var canonicalPlayerIssue = playerRelease.Length > 0 && !OtherPlatform.IsMatch(symptom) &&
            mentionedReleases.All(item => item.Value.Equals(playerRelease, StringComparison.OrdinalIgnoreCase));
        var automaticCheck = canonicalPlayerIssue && !ocrAmbiguous && TimerIssue.IsMatch(symptom)
            ? "PlayerBuffDuration" : "";
        // 只读项目维护的群聊话术，模型不继承历史客服回答中的具体规则和承诺。
        var styleGuide = LocalStyle(workspace);
        return new
        {
            question = text, transcript, historicalChat = oldAnswers, version, evidence,
            deploymentEvidence = version,
            ocrAmbiguous, ocrOriginalAlternate = transcript[root].ocrAlternate,
            ocrLatestAlternate = followup ? transcript[^1].ocrAlternate : null,
            playerRelease, styleGuide,
            automaticCheck,
            reproductionChecks = canonicalPlayerIssue ? DesktopReproduction.Checks : [],
            latestSupplement = latest,
            previousDraft = followup && input.PreviousDraft is { Length: > 0 and <= 2000 }
                ? ReplyEngine.Redact(input.PreviousDraft) : "",
            historyCount = history.Length, historicalMatches = past.Length,
        };
    }

    public async Task<SourceNote[]> Search(ResearchTool tool, CancellationToken stop, bool persist = true,
        string? sourceRoot = null)
    {
        var research = Research(sourceRoot);
        if (research is null)
            return [];
        try
        {
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(stop);
            timeout.CancelAfter(TimeSpan.FromSeconds(10));
            var found = await research.Execute(tool, timeout.Token, storeTool: persist);
            return found.Select(x => new SourceNote($"{x.File}:{x.Line}", x.Text,
                $"{research.Label}，SHA-256 {x.Version}")).ToArray();
        }
        catch (Exception error) when (error is IOException or System.ComponentModel.Win32Exception ||
            error is OperationCanceledException && !stop.IsCancellationRequested)
        {
            log.LogInformation("本地源码检索暂不可用，错误类型 {Type}。", error.GetType().Name);
            return [];
        }
    }

    private SourceResearch? Research(string? sourceRoot = null)
    {
        var active = project.ActiveRoot;
        var root = string.IsNullOrWhiteSpace(sourceRoot) ? active : SourceRevisionRoot(sourceRoot);
        if (root is null)
            return null;
        var data = options.DataDirectory.Length > 0
            ? options.DataDirectory : Path.Combine(root, ".build/vom-support/runtime");
        var label = string.Equals(root, active, StringComparison.OrdinalIgnoreCase)
            ? "本地工作区" : "线上源码回退副本 " + Path.GetFileName(root);
        return new(root, options.Desktop.Ripgrep, data, label);
    }

    private string? SourceRevisionRoot(string candidate)
    {
        try
        {
            var root = Path.GetFullPath(candidate).TrimEnd(Path.DirectorySeparatorChar);
            var data = options.DataDirectory.Length > 0
                ? Path.GetFullPath(options.DataDirectory)
                : project.ActiveRoot is { } active ? Path.Combine(active, ".build/vom-support/runtime") : "";
            var allowed = Path.Combine(data, "source-revisions");
            if (data.Length == 0 || !root.StartsWith(allowed + Path.DirectorySeparatorChar,
                    StringComparison.OrdinalIgnoreCase) || !Path.GetFileName(root).StartsWith('r') ||
                !Directory.Exists(Path.Combine(root, "PoooMu_C", "Client.Main")) ||
                !Directory.Exists(Path.Combine(root, "PoooMu_Server", "src", "GameLogic")))
                return null;
            return root;
        }
        catch (ArgumentException) { return null; }
    }

    private string LocalStyle(string? root)
    {
        try
        {
            // 项目可能带本机维护的话术资料；独立运行时使用随应用部署的资料。
            const string relative = "knowledge/群客服答复风格.md";
            var local = root is null ? "" : Path.Combine(root, "tools/VoMSupport", relative);
            var raw = File.ReadAllText(File.Exists(local) ? local : Path.Combine(environment.ContentRootPath, relative));
            var outgoing = raw.Split("## 样本来源", StringSplitOptions.None)[0];
            return outgoing[..Math.Min(outgoing.Length, 2200)];
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { return ""; }
    }

    public async Task<object?> Recipe(ResearchRecipeRequest request, CancellationToken stop)
    {
        var research = Research();
        if (research is null)
            return null;
        // 创建、发现和重放是同一资源；重放每次读当前源码，历史报告不能覆盖本次证据。
        if (request.Action == "create" && SourceResearch.ParsePlan(request.Plan) is { } tool && tool.Title.Length >= 2)
            return new { id = research.SaveTool(tool), tool.Title, tool.Steps };
        if (request.Action == "list" && request.Query is not { Length: > 60 })
            return research.FindTools(request.Query ?? "");
        if (request.Action == "run" && request.Id is { Length: 16 } id && research.LoadTool(id) is { } saved)
            return await Search(saved, stop, persist: false);
        return null;
    }

    private static ChatEvent[] FindPast(ChatEvent[] rows, string[] terms)
    {
        if (terms.Length == 0)
            return [];
        var anchors = rows.Select((row, i) => (Index: i, Rank: terms.Count(term =>
            row.Text.Contains(term, StringComparison.OrdinalIgnoreCase))))
            .Where(x => x.Rank > 0).OrderByDescending(x => x.Rank).ThenByDescending(x => x.Index).Take(3);
        return anchors.SelectMany(match => rows.Skip(match.Index).Take(3)
            .TakeWhile(row => row.At - rows[match.Index].At < TimeSpan.FromMinutes(3)))
            .DistinctBy(x => x.Id).Take(8).ToArray();
    }

    private static string Canonical(string text) =>
        string.Concat(text.Normalize(NormalizationForm.FormKC).Where(c => !char.IsWhiteSpace(c)));

    private static string[] Terms(string question) =>
        UsefulWord.Matches(Regex.Replace(question, @"^(?:@\S+\s+|请问|客服|有没有人|为什么|怎么|如何)+", ""))
            .SelectMany(x => x.Length <= 5 ? [x.Value] :
                Enumerable.Range(0, Math.Min(x.Length - 2, 7)).Select(i => x.Value.Substring(i, 3)))
            .Where(x => x is not ("为什么" or "怎么办" or "有没有" or "能不能"))
            .Distinct(StringComparer.OrdinalIgnoreCase).Take(10).ToArray();

    private static string LocalOnlineArtifactVersion(string workspace)
    {
        static string Read(string path)
        {
            try
            {
                using var marker = JsonDocument.Parse(File.ReadAllBytes(path));
                return marker.RootElement.TryGetProperty("Version", out var version) &&
                    version.ValueKind == JsonValueKind.String ? version.GetString() ?? "" : "";
            }
            catch (Exception error) when (error is IOException or JsonException or UnauthorizedAccessException)
            { return ""; }
        }
        var server = Read(Path.Combine(workspace, "Latest/Online/Server/.mu-latest.json"));
        var windows = Read(Path.Combine(workspace, "Latest/Online/Windows/.mu-latest.json"));
        // 玩家侧问题先看 Windows 槽，服务端规则同时保留 Server 槽；两个版本不是一个构建批次。
        return string.Join(" · ", new[]
        {
            windows.Length > 0 ? "Online/Windows " + windows : "",
            server.Length > 0 ? "Online/Server " + server : ""
        }.Where(value => value.Length > 0));
    }
}
