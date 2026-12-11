using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Microsoft.AspNetCore.WebUtilities;

namespace VoMSupport;

internal sealed class WeComAccess(SupportOptions settings, IHttpClientFactory clients)
{
    private readonly SemaphoreSlim refresh = new(1, 1);
    private string token = "";
    private DateTimeOffset tokenExpiry;
    private string agentTicket = "";
    private DateTimeOffset ticketExpiry;

    public string CreateAuthorizationUrl(HttpResponse response)
    {
        var state = Convert.ToHexString(RandomNumberGenerator.GetBytes(24));
        response.Cookies.Append("vom_oauth_state", state, new CookieOptions
        {
            HttpOnly = true, Secure = true, SameSite = SameSiteMode.Lax, MaxAge = TimeSpan.FromMinutes(5)
        });
        return QueryHelpers.AddQueryString("https://open.weixin.qq.com/connect/oauth2/authorize", new Dictionary<string, string?>
        {
            ["appid"] = settings.WeCom.CorpId,
            ["redirect_uri"] = settings.PublicOrigin.TrimEnd('/') + "/auth/wecom/callback",
            ["response_type"] = "code", ["scope"] = "snsapi_base", ["agentid"] = settings.WeCom.AgentId,
            ["state"] = state
        }) + "#wechat_redirect";
    }

    public async Task<string> GetMember(string code, CancellationToken stop)
    {
        var accessToken = await AccessToken(stop);
        using var result = await Call("/cgi-bin/auth/getuserinfo", new() { ["access_token"] = accessToken, ["code"] = code }, stop);
        return result.RootElement.Text("userid") is { Length: > 0 } member ? member : result.RootElement.Text("UserId");
    }

    public async Task<object> Sign(string page, CancellationToken stop)
    {
        if (!Uri.TryCreate(page, UriKind.Absolute, out var uri) || uri.Fragment.Length > 0 ||
            !string.Equals(uri.GetLeftPart(UriPartial.Authority), settings.PublicOrigin.TrimEnd('/'), StringComparison.OrdinalIgnoreCase) ||
            uri.AbsolutePath != "/sidebar")
            throw new ArgumentException("签名页面与侧栏可信域名不符。");
        var accessToken = await AccessToken(stop);
        await refresh.WaitAsync(stop);
        try
        {
            if (ticketExpiry <= DateTimeOffset.UtcNow)
            {
                using var result = await Call("/cgi-bin/ticket/get", new()
                {
                    ["access_token"] = accessToken, ["type"] = "agent_config"
                }, stop);
                agentTicket = result.RootElement.Text("ticket");
                ticketExpiry = Expiry(result.RootElement);
                if (agentTicket.Length == 0)
                    throw new HttpRequestException("企微未返回应用签名票据。");
            }
            // SHA-1 是企微 JS-SDK 协议规定的签名算法。签名使用客户端传来的原始页面 URL。
            var nonceStr = Convert.ToHexString(RandomNumberGenerator.GetBytes(16));
            var timestamp = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
            var signText = $"jsapi_ticket={agentTicket}&noncestr={nonceStr}&timestamp={timestamp}&url={page}";
            var signature = Convert.ToHexString(SHA1.HashData(Encoding.UTF8.GetBytes(signText))).ToLowerInvariant();
            return new { timestamp, nonceStr, signature };
        }
        finally { refresh.Release(); }
    }

    private async Task<string> AccessToken(CancellationToken stop)
    {
        await refresh.WaitAsync(stop);
        try
        {
            if (tokenExpiry > DateTimeOffset.UtcNow && token.Length > 0)
                return token;
            using var result = await Call("/cgi-bin/gettoken", new()
            {
                ["corpid"] = settings.WeCom.CorpId, ["corpsecret"] = settings.WeCom.AppSecret
            }, stop);
            token = result.RootElement.Text("access_token");
            tokenExpiry = Expiry(result.RootElement);
            if (token.Length == 0)
                throw new HttpRequestException("企微未返回应用凭证。");
            return token;
        }
        finally { refresh.Release(); }
    }

    private async Task<JsonDocument> Call(string path, Dictionary<string, string?> query, CancellationToken stop)
    {
        using var response = await clients.CreateClient("wecom")
            .GetAsync(QueryHelpers.AddQueryString("https://qyapi.weixin.qq.com" + path, query), stop);
        response.EnsureSuccessStatusCode();
        var result = JsonDocument.Parse(await response.Content.ReadAsStringAsync(stop));
        if (result.RootElement.Child("errcode").ValueKind == JsonValueKind.Number &&
            result.RootElement.Child("errcode").GetInt32() != 0)
        {
            var code = result.RootElement.Child("errcode").GetInt32();
            result.Dispose();
            throw new HttpRequestException($"企业微信接口返回错误码 {code}。");
        }
        return result;
    }

    private static DateTimeOffset Expiry(JsonElement result) => DateTimeOffset.UtcNow.AddSeconds(
        result.Child("expires_in").ValueKind == JsonValueKind.Number
            ? Math.Max(0, result.Child("expires_in").GetInt32() - 120) : 0);
}
