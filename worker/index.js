/**
 * Cloudflare Worker 中转层（用于国内阿里云服务器代理海外 RSS 与 Telegram API）
 *
 * 必需环境变量（Cloudflare Worker Settings -> Variables and Secrets）：
 * - PROXY_KEY: 自定义鉴权密钥，与客户端 X-Proxy-Key 一致
 * - TG_BOT_TOKEN: Telegram Bot Token（可选，若客户端通过 X-TG-Token 传入则优先使用环境变量）
 *
 * 路由：
 * - GET  /rss?url=<encoded_url>   代理抓取海外 RSS / Atom
 * - POST /tg/<method>             代理转发 Telegram Bot API（如 /tg/sendMessage）
 */

const JSON_HEADERS = { "content-type": "application/json; charset=utf-8" };

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: JSON_HEADERS });
}

function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const encoder = new TextEncoder();
  const bufA = encoder.encode(a);
  const bufB = encoder.encode(b);
  if (bufA.byteLength !== bufB.byteLength) return false;
  let diff = 0;
  for (let i = 0; i < bufA.byteLength; i++) {
    diff |= bufA[i] ^ bufB[i];
  }
  return diff === 0;
}

function isAllowedTargetUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return false;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return false;
  }
  const host = parsed.hostname.toLowerCase();
  if (
    host === "localhost" ||
    host === "127.0.0.1" ||
    host === "::1" ||
    host.endsWith(".local") ||
    host.startsWith("10.") ||
    host.startsWith("192.168.") ||
    /^172\.(1[6-9]|2\d|3[01])\./.test(host)
  ) {
    return false;
  }
  return true;
}

async function handleRssProxy(request, url) {
  const target = url.searchParams.get("url");
  if (!target || !isAllowedTargetUrl(target)) {
    return jsonResponse({ ok: false, error: "Invalid or missing 'url' parameter" }, 400);
  }

  try {
    const upstream = await fetch(target, {
      method: "GET",
      redirect: "follow",
      headers: {
        "User-Agent": "ai-digest-bot/1.0 (+https://github.com/ai-digest)",
        Accept: "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
      },
    });

    const body = await upstream.text();
    const contentType = upstream.headers.get("content-type") || "application/xml; charset=utf-8";

    return new Response(body, {
      status: upstream.status,
      headers: {
        "content-type": contentType,
        "cache-control": "public, max-age=300",
      },
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: `Upstream fetch failed: ${err.message}` }, 502);
  }
}

async function handleTelegramProxy(request, env, method) {
  if (!/^[a-zA-Z0-9_]+$/.test(method)) {
    return jsonResponse({ ok: false, error: "Invalid Telegram API method" }, 400);
  }

  const botToken = env.TG_BOT_TOKEN || request.headers.get("X-TG-Token");
  if (!botToken) {
    return jsonResponse({ ok: false, error: "Missing TG_BOT_TOKEN" }, 500);
  }

  const tgUrl = `https://api.telegram.org/bot${botToken}/${method}`;
  try {
    const payload = await request.text();
    const upstream = await fetch(tgUrl, {
      method: "POST",
      headers: {
        "content-type": request.headers.get("content-type") || "application/json",
      },
      body: payload,
    });

    const respText = await upstream.text();
    return new Response(respText, {
      status: upstream.status,
      headers: JSON_HEADERS,
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: `Telegram proxy failed: ${err.message}` }, 502);
  }
}

export default {
  async fetch(request, env) {
    // 强制校验 X-Proxy-Key
    if (!env.PROXY_KEY) {
      return jsonResponse({ ok: false, error: "Server PROXY_KEY is not configured" }, 500);
    }
    const providedKey = request.headers.get("X-Proxy-Key") || "";
    if (!timingSafeEqual(providedKey, env.PROXY_KEY)) {
      return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
    }

    const url = new URL(request.url);
    const { pathname } = url;

    if (request.method === "GET" && pathname === "/rss") {
      return handleRssProxy(request, url);
    }

    if (request.method === "POST" && pathname.startsWith("/tg/")) {
      const method = pathname.slice("/tg/".length);
      return handleTelegramProxy(request, env, method);
    }

    if (request.method === "GET" && pathname === "/health") {
      return jsonResponse({ ok: true, service: "ai-digest-worker" });
    }

    return jsonResponse({ ok: false, error: "Not Found" }, 404);
  },
};
