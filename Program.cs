using System.Net;
using System.Security.Claims;
using Microsoft.AspNetCore.Authentication;
using Microsoft.AspNetCore.Authentication.Cookies;
using Microsoft.AspNetCore.DataProtection;
using VoMSupport;

var builder = WebApplication.CreateBuilder(args);
var configuredPath = Environment.GetEnvironmentVariable("VOM_SUPPORT_CONFIG");
if (!string.IsNullOrWhiteSpace(configuredPath))
    builder.Configuration.AddJsonFile(Path.GetFullPath(configuredPath), optional: false);
var options = builder.Configuration.GetSection("Support").Get<SupportOptions>() ?? new();
var dataDirectory = options.DataDirectory.Length > 0
    ? Path.GetFullPath(options.DataDirectory)
    : Path.GetFullPath(Path.Combine(builder.Environment.ContentRootPath, "../../.build/vom-support/runtime"));
if (options.Demo && (options.Archive.Enabled || options.WeCom.Enabled))
    throw new InvalidOperationException("演示环境与真实会话必须分别启动。");
if (options.WeCom.Enabled && (!Uri.TryCreate(options.PublicOrigin, UriKind.Absolute, out var origin) ||
    origin.Scheme != Uri.UriSchemeHttps || origin.AbsolutePath != "/" || origin.Query.Length > 0 ||
    origin.Fragment.Length > 0 || origin.UserInfo.Length > 0 || origin.IsLoopback))
    throw new InvalidOperationException("企微侧栏须使用独立的 HTTPS 可信域名。");

builder.Services.AddSingleton(options);
builder.Services.AddSingleton(_ => new SupportStore(dataDirectory));
builder.Services.AddSingleton<ArchiveHealth>();
builder.Services.AddSingleton<WeComAccess>();
builder.Services.AddHostedService<ArchiveWorker>();
builder.Services.AddHostedService<MoectHistoryWorker>();
builder.Services.AddSingleton<ReplyEngine>();
builder.Services.AddSingleton<ProjectWorkspace>();
builder.Services.AddSingleton<DesktopSupport>();
builder.Services.AddSingleton<DesktopReproduction>();
builder.Services.AddHostedService(services => services.GetRequiredService<ReplyEngine>());
var keyRing = builder.Services.AddDataProtection().PersistKeysToFileSystem(
    new DirectoryInfo(Path.Combine(dataDirectory, "auth-keys")));
if (OperatingSystem.IsWindows() && !options.Demo)
    keyRing.ProtectKeysWithDpapi();
builder.Services.AddAuthentication(CookieAuthenticationDefaults.AuthenticationScheme).AddCookie(cookie =>
{
    cookie.Cookie.Name = "__Host-vom-support";
    cookie.Cookie.SameSite = SameSiteMode.Lax;
    cookie.Cookie.HttpOnly = true;
    cookie.Cookie.SecurePolicy = CookieSecurePolicy.Always;
    cookie.Cookie.Path = "/";
    cookie.ExpireTimeSpan = TimeSpan.FromHours(8);
    cookie.Events.OnRedirectToLogin = context =>
    {
        context.Response.StatusCode = StatusCodes.Status401Unauthorized;
        return Task.CompletedTask;
    };
});
builder.Services.AddHttpClient("knowledge", x => x.Timeout = TimeSpan.FromSeconds(6))
    .ConfigurePrimaryHttpMessageHandler(() => ApiTransport(options.Knowledge.BaseUrl));
builder.Services.AddHttpClient("reasoning", x => x.Timeout = TimeSpan.FromSeconds(40))
    .ConfigurePrimaryHttpMessageHandler(() => ApiTransport(options.Model.BaseUrl));
builder.Services.AddHttpClient("wecom", x => x.Timeout = TimeSpan.FromSeconds(10))
    .ConfigurePrimaryHttpMessageHandler(() => new HttpClientHandler { AllowAutoRedirect = false });
// 企微部分接口将令牌带在请求 URL，禁止 HTTP 客户端记录整条 URL。
builder.Logging.AddFilter("System.Net.Http.HttpClient", LogLevel.None);
builder.Logging.AddFilter("Microsoft.AspNetCore.Hosting.Diagnostics", LogLevel.Warning);
if (builder.Configuration["urls"] is null)
    builder.WebHost.UseUrls("http://127.0.0.1:5198");

var app = builder.Build();
app.Use(async (context, next) =>
{
    if (options.Demo && !Local(context))
    {
        context.Response.StatusCode = 403;
        return;
    }
    if (context.Request.Path.StartsWithSegments("/api") || context.Request.Path.StartsWithSegments("/desktop") ||
        context.Request.Path.StartsWithSegments("/auth") || context.Request.Path == "/sidebar")
        context.Response.Headers.CacheControl = "no-store";
    context.Response.Headers["Referrer-Policy"] = "no-referrer";
    context.Response.Headers["X-Content-Type-Options"] = "nosniff";
    context.Response.Headers.ContentSecurityPolicy =
        "default-src 'self'; script-src 'self' https://wwcdn.weixin.qq.com; connect-src 'self'; " +
        "style-src 'self'; base-uri 'none'; form-action 'self'; object-src 'none'";
    await next();
});
app.UseAuthentication();
app.UseStaticFiles();

if (options.Demo)
    DemoSeed(app.Services.GetRequiredService<SupportStore>());

app.MapGet("/", () => Results.Redirect("/sidebar"));
app.MapGet("/sidebar", (HttpContext context, WeComAccess wecom) =>
{
    if (Member(context).Length == 0)
        return options.WeCom.Enabled
            ? Results.Redirect(wecom.CreateAuthorizationUrl(context.Response))
            : Results.Problem("企微侧栏尚未配置。检查本机 /probe；演示须显式开启 Demo。", statusCode: 503);
    return Results.File(Path.Combine(app.Environment.WebRootPath, "sidebar.html"), "text/html; charset=utf-8");
});
app.MapGet("/auth/wecom/callback", async (HttpContext context, WeComAccess wecom, string? code, string? state) =>
{
    if (!options.WeCom.Enabled || string.IsNullOrEmpty(code) || string.IsNullOrEmpty(state) ||
        !context.Request.Cookies.TryGetValue("vom_oauth_state", out var expected) || state != expected)
        return Results.BadRequest("授权已失效，请从企微聊天工具栏重新打开。");
    context.Response.Cookies.Delete("vom_oauth_state", new CookieOptions { Secure = true, Path = "/" });
    try
    {
        var member = await wecom.GetMember(code, context.RequestAborted);
        if (member.Length == 0 || !options.WeCom.Staff.Contains(member) && !options.WeCom.Technicians.Contains(member))
            return Results.StatusCode(403);
        var identity = new ClaimsIdentity([new Claim(ClaimTypes.NameIdentifier, member)], CookieAuthenticationDefaults.AuthenticationScheme);
        await context.SignInAsync(new ClaimsPrincipal(identity));
        return Results.Redirect("/sidebar");
    }
    catch (Exception e) when (e is HttpRequestException or OperationCanceledException)
    {
        return Results.Problem("企业微信身份验证失败，请检查自建应用权限和回调域名。", statusCode: 502);
    }
});
app.MapGet("/probe", (HttpContext context, SupportStore store, ArchiveHealth health) =>
{
    if (!Local(context))
        return Results.NotFound();
    var state = store.Read();
    var probe = state.Probe;
    var verified = options.Archive.Enabled && options.Archive.ProbeText.Length > 0 &&
        probe?.MarkerHash == ArchiveFilter.Fingerprint(options.Archive.ProbeText);
    return Results.Ok(new { health.State, health.LastSuccessfulPoll, verified, capturedAt = verified ? probe?.At : null,
        moectHistoryCount = state.MoectMessages.Count(x => x.Room == options.MoectHistory.Session) });
});

app.MapPost("/desktop/project", (HttpContext ctx, DesktopSupport desktop, ProjectWorkspace project, ProjectSelection input) =>
{
    if (!Local(ctx) || !desktop.Authorize(ctx.Request.Headers["X-Desktop-Key"].ToString()))
        return Results.NotFound();
    try { return Results.Ok(input.Root is null ? project.Describe() : project.Save(input.Root)); }
    catch (ArgumentException) { return Results.Ok(new { error = "请选择包含 PoooMu_C 和 PoooMu_Server 源码的项目根目录。" }); }
    catch (Exception error) when (error is IOException or UnauthorizedAccessException or NotSupportedException)
    { return Results.Ok(new { error = "项目设置暂时无法保存，请检查本机存储权限。" }); }
});
app.MapPost("/desktop/draft", async (HttpContext ctx, DesktopSupport desktop, DesktopQuestion input) =>
{
    if (!Local(ctx) || !desktop.Authorize(ctx.Request.Headers["X-Desktop-Key"].ToString()))
        return Results.NotFound();
    if (input.Group is not { Length: > 0 and <= 160 } || input.Lines is not { Length: > 0 and <= 12 } ||
        input.Lines.Any(x => x is not { Text.Length: > 0 and <= 700 }))
        return Results.BadRequest();
    try { return Results.Ok(await desktop.Prepare(input, ctx.RequestAborted)); }
    catch (Exception error) when (error is HttpRequestException or System.Text.Json.JsonException or InvalidDataException)
    { return Results.Problem("草稿生成失败，请检查模型 API 后重试。", statusCode: 502); }
});
app.MapPost("/desktop/research", async (HttpContext ctx, DesktopSupport desktop, System.Text.Json.JsonElement input) =>
{
    if (!Local(ctx) || !desktop.Authorize(ctx.Request.Headers["X-Desktop-Key"].ToString()))
        return Results.NotFound();
    var plan = SourceResearch.ParsePlan(input);
    var sourceRoot = input.ValueKind == System.Text.Json.JsonValueKind.Object &&
        input.TryGetProperty("sourceRoot", out var root) && root.ValueKind == System.Text.Json.JsonValueKind.String
        ? root.GetString() : null;
    return plan is null ? Results.BadRequest() : Results.Ok(await desktop.Search(plan, ctx.RequestAborted, persist: false, sourceRoot));
});
app.MapPost("/desktop/research-tools", async (HttpContext ctx, DesktopSupport desktop, ResearchRecipeRequest input) =>
{
    if (!Local(ctx) || !desktop.Authorize(ctx.Request.Headers["X-Desktop-Key"].ToString()))
        return Results.NotFound();
    var result = await desktop.Recipe(input, ctx.RequestAborted);
    return result is null ? Results.BadRequest() : Results.Ok(result);
});
app.MapPost("/desktop/reproduce", async (HttpContext ctx, DesktopSupport desktop, DesktopReproduction reproduction,
    ReproductionRequest input) =>
{
    if (!Local(ctx) || !desktop.Authorize(ctx.Request.Headers["X-Desktop-Key"].ToString()))
        return Results.NotFound();
    var result = await reproduction.Run(input, ctx.RequestAborted);
    return result is null ? Results.BadRequest() : Results.Ok(result);
});
app.MapPost("/desktop/reproduce/status", (HttpContext ctx, DesktopSupport desktop, DesktopReproduction reproduction,
    System.Text.Json.JsonElement input) =>
{
    if (!Local(ctx) || !desktop.Authorize(ctx.Request.Headers["X-Desktop-Key"].ToString()))
        return Results.NotFound();
    var result = input.ValueKind == System.Text.Json.JsonValueKind.Object && input.TryGetProperty("jobId", out var job) &&
        job.ValueKind == System.Text.Json.JsonValueKind.String ? reproduction.Receipt(job.GetString()!) : null;
    return result is null ? Results.NotFound() : Results.Ok(result);
});

var api = app.MapGroup("/api");
api.AddEndpointFilter(async (invocation, next) =>
{
    var context = invocation.HttpContext;
    if (Member(context).Length == 0)
        return Results.Unauthorized();
    // 只有本应用脚本显式附带请求头才允许改动；普通跨站表单无法提交确认操作。
    if (!HttpMethods.IsGet(context.Request.Method) && context.Request.Headers["X-Support-Action"] != "sidebar")
        return Results.StatusCode(403);
    return await next(invocation);
});

api.MapGet("/session", (HttpContext ctx) => Results.Ok(new
{
    demo = options.Demo,
    canSupport = IsStaff(ctx),
    canTriage = IsTech(ctx),
    corp = options.Demo ? "" : options.WeCom.CorpId,
    agent = options.Demo ? "" : options.WeCom.AgentId
}));
api.MapGet("/js-signature", async (HttpContext ctx, WeComAccess access, string url) =>
{
    if (options.Demo || !IsStaff(ctx))
        return Results.StatusCode(403);
    try { return Results.Ok(await access.Sign(url, ctx.RequestAborted)); }
    catch (ArgumentException) { return Results.BadRequest("侧栏签名地址不正确。"); }
    catch (Exception e) when (e is HttpRequestException or OperationCanceledException)
    { return Results.Problem("企微 JS-SDK 签名失败，请检查可信域名和应用权限。", statusCode: 502); }
});
api.MapGet("/draft/private", (HttpContext ctx, SupportStore store, ReplyEngine engine, string player) =>
{
    if (!IsStaff(ctx))
        return Results.StatusCode(403);
    var data = store.Read();
    var staff = Member(ctx);
    var latest = data.Messages.LastOrDefault(x => !x.IsGroup && x.Staff == staff && x.Player == player);
    if (latest is null || !latest.Incoming || data.Sent.Contains(latest.Id))
        return Results.Ok(new { item = (object?)null, status = latest is null ? "等待该会话的玩家反馈" : "没有待答复的问题" });
    return Results.Ok(new { item = Present(latest, data), status = engine.Status });
});
api.MapGet("/draft/groups", (HttpContext ctx, SupportStore store, ReplyEngine engine, ArchiveHealth health) =>
{
    if (!IsStaff(ctx))
        return Results.StatusCode(403);
    var data = store.Read();
    var items = data.Messages.Where(x => x.IsGroup && x.Incoming &&
            GroupTitle(x, data).Length > 0 && !data.Sent.Contains(x.Id) &&
            (!data.Drafts.TryGetValue(x.Id, out var value) || value.Kind != "ignore"))
        .GroupBy(x => x.Thread).Select(x => x.Last())
        .OrderByDescending(x => x.At).Take(30).Select(x => Present(x, data)).ToArray();
    return Results.Ok(new { items, status = options.Demo ? "演示消息" : health.State, model = engine.Status });
});
api.MapGet("/history/group", (HttpContext ctx, SupportStore store, ReplyEngine engine) =>
{
    if (!IsStaff(ctx))
        return Results.StatusCode(403);
    // 只展示绑定群的文本历史，历史输入与企微私聊待办独立。
    var history = store.Read().MoectMessages.Where(x => x.Room == options.MoectHistory.Session).ToArray();
    return Results.Ok(new
    {
        count = history.Length,
        modelReady = engine.ModelReady,
        items = history.Reverse().Where(x => x.Incoming).Take(30)
            .Select(x => new { source = x.Id, text = ReplyEngine.Redact(x.Text), x.At })
    });
});
api.MapPost("/history/draft", async (HttpContext ctx, SupportStore store, ReplyEngine engine, HistoryDraft request) =>
{
    if (!IsStaff(ctx))
        return Results.StatusCode(403);
    var data = store.Read();
    var target = data.MoectMessages.FirstOrDefault(x =>
        x.Room == options.MoectHistory.Session && x.Incoming && x.Id == request.Source);
    if (target is null)
        return Results.NotFound();
    if (!engine.ModelReady)
        return Results.Problem("尚未配置模型 API。", statusCode: 503);
    // 客服选中历史消息才生成草稿，导入只写本机历史。
    try { return Results.Ok(await engine.MakeHistoryDraft(data, target, ctx.RequestAborted)); }
    catch (Exception error) when (error is HttpRequestException or System.Text.Json.JsonException or InvalidDataException)
    { return Results.Problem("历史草稿生成失败，请检查资料或模型 API 后重试。", statusCode: 502); }
});
api.MapPost("/draft/send-check", (HttpContext ctx, SupportStore store, DraftAction request) =>
{
    if (!IsStaff(ctx))
        return Results.StatusCode(403);
    if (string.IsNullOrEmpty(request.Player) || !store.ReservePrivateSend(request.Source, Member(ctx), request.Player))
        return Results.Conflict("该会话有新消息或草稿已处理，请刷新后核对。");
    return Results.Ok(new { permitted = true });
});
api.MapPost("/draft/sent", (HttpContext ctx, SupportStore store, DraftAction request) =>
{
    var data = store.Read();
    if (!IsStaff(ctx) || FindDraft(data, ctx, request.Source) is not { } item)
        return Results.NotFound();
    if (!item.IsGroup && !data.PendingSend.Contains(item.Id) && !data.Sent.Contains(item.Id))
        return Results.Conflict("该草稿没有待核对的发送记录。");
    store.MarkSent(request.Source);
    return Results.NoContent();
});
api.MapPost("/draft/not-sent", (HttpContext ctx, SupportStore store, DraftAction request) =>
{
    if (!IsStaff(ctx) || FindDraft(store.Read(), ctx, request.Source) is not { IsGroup: false } item)
        return Results.NotFound();
    store.ClearPendingSend(item.Id);
    return Results.NoContent();
});
api.MapPost("/bugs", (HttpContext ctx, SupportStore store, ConfirmBug request) =>
{
    if (!IsStaff(ctx) || FindDraft(store.Read(), ctx, request.Source) is not { } item)
        return Results.NotFound();
    if (!request.Confirmed || string.IsNullOrWhiteSpace(request.Title) || string.IsNullOrWhiteSpace(request.Details))
        return Results.BadRequest("请核实为 Bug 并填写标题与复现或证据。");
    var ticket = store.ConfirmBug(item, ReplyEngine.Limit(request.Title, 120), ReplyEngine.Limit(request.Details, 2500), Member(ctx));
    return Results.Ok(new { ticket.Number, ticket.Status });
});
api.MapGet("/bugs", (HttpContext ctx, SupportStore store) => Results.Ok(store.Read().Bugs
    .Where(x => IsTech(ctx) || x.Reviewer == Member(ctx)).Reverse().Select(x => new
    { x.Number, x.Title, x.Details, x.Channel, x.Status, x.Resolution, x.CreatedAt, x.PlayerEvidence })));
api.MapPost("/bugs/{number}", (HttpContext ctx, SupportStore store, string number, ResolveBug request) =>
{
    if (!IsTech(ctx))
        return Results.StatusCode(403);
    if (request.Status is not ("处理中" or "已处理") ||
        request.Status == "已处理" && string.IsNullOrWhiteSpace(request.Resolution))
        return Results.BadRequest("请选择处理状态，结束时填写处理结果。");
    var result = store.UpdateBug(number, request.Status, ReplyEngine.Limit(request.Resolution ?? "", 2000));
    return result is null ? Results.NotFound() : Results.Ok(new { result.Number, result.Status });
});

app.Run();

string Member(HttpContext ctx)
{
    if (options.Demo && Local(ctx))
        return "demo-support";
    var member = ctx.User.FindFirstValue(ClaimTypes.NameIdentifier) ?? "";
    return options.WeCom.Staff.Contains(member) || options.WeCom.Technicians.Contains(member) ? member : "";
}
bool IsStaff(HttpContext ctx) => options.Demo && Local(ctx) || options.WeCom.Staff.Contains(Member(ctx));
bool IsTech(HttpContext ctx) => options.Demo && Local(ctx) || options.WeCom.Technicians.Contains(Member(ctx));
static bool Local(HttpContext ctx) => ctx.Connection.RemoteIpAddress is { } address && IPAddress.IsLoopback(address) &&
    ctx.Request.Host.Host is "localhost" or "127.0.0.1" or "[::1]" or "::1";
static HttpClientHandler ApiTransport(string url) => new()
{
    AllowAutoRedirect = false,
    // 本机知识库与本地兼容模型应直连，避免系统代理截走回环请求。
    UseProxy = !Uri.TryCreate(url, UriKind.Absolute, out var endpoint) || !endpoint.IsLoopback
};
string GroupTitle(ChatEvent item, SupportData data) => options.Demo ? "一区玩家交流 · 演示" :
    ArchiveFilter.GroupName(item.Room, options.Archive, data.Probe);

ChatEvent? FindDraft(SupportData data, HttpContext ctx, string source)
{
    var item = data.Messages.FirstOrDefault(x => x.Id == source && x.Incoming);
    if (item is null)
        return null;
    return (item.IsGroup ? GroupTitle(item, data).Length > 0 : item.Staff == Member(ctx)) ? item : null;
}

object Present(ChatEvent item, SupportData state)
{
    state.Drafts.TryGetValue(item.Id, out var draft);
    return new
    {
        source = item.Id, item.Text, item.At, channel = item.IsGroup ? GroupTitle(item, state) : "当前企微私聊",
        isGroup = item.IsGroup, draft, pendingSend = state.PendingSend.Contains(item.Id),
        ticket = state.Bugs.FirstOrDefault(x => x.Source == item.Id)?.Number
    };
}

static void DemoSeed(SupportStore store)
{
    if (store.Read().Sequence > 0)
        return;
    var now = DateTimeOffset.UtcNow.AddMinutes(-1);
    store.SaveArchive(1, null,
    [
        new("demo-private", "", "demo-support", "demo-player", "我在一区充值中心付完了，奇迹币没到账，怎么查？", now, true),
        new("demo-group", "demo-room", "", "demo-player2", "周五帝国要塞进图后，候场倒计时一直没动，新开客户端也一样。", now, true),
        new("demo-group-2", "demo-room", "", "demo-player3", "月卡按钮一直提示支付结果确认中，代币已经够了。", now.AddSeconds(5), true)
    ]);
}

internal sealed record DraftAction(string Source, string? Player);
internal sealed record HistoryDraft(string Source);
internal sealed record ConfirmBug(string Source, string Title, string Details, bool Confirmed);
internal sealed record ResolveBug(string Status, string? Resolution);
