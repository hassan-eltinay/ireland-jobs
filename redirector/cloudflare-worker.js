const OPENED_BUTTON_TEXT = "✅ Opened — View job";
const ALLOWED_TARGET_HOSTS = new Set(["irishtalents.com"]);
const encoder = new TextEncoder();

function textResponse(message, status) {
  return new Response(message, {
    status,
    headers: {
      "content-type": "text/plain; charset=utf-8",
      "cache-control": "no-store",
    },
  });
}

function toHex(buffer) {
  return Array.from(new Uint8Array(buffer), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

async function hasValidSignature(secret, signingValue, providedSignature) {
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const expectedSignature = toHex(
    await crypto.subtle.sign("HMAC", key, encoder.encode(signingValue)),
  );
  const provided = (providedSignature || "").toLowerCase();

  if (expectedSignature.length !== provided.length) {
    return false;
  }

  let difference = 0;
  for (let index = 0; index < expectedSignature.length; index += 1) {
    difference |= expectedSignature.charCodeAt(index) ^ provided.charCodeAt(index);
  }
  return difference === 0;
}

export default {
  async fetch(request, env) {
    if (request.method !== "GET") {
      return textResponse("Method not allowed", 405);
    }

    const requestUrl = new URL(request.url);
    const chatId = requestUrl.searchParams.get("chat_id") || "";
    const messageId = requestUrl.searchParams.get("message_id") || "";
    const target = requestUrl.searchParams.get("target") || "";
    const signature = requestUrl.searchParams.get("sig") || "";

    if (!chatId || !/^\d+$/.test(messageId) || !target || !signature) {
      return textResponse("Invalid request.", 400);
    }

    let targetUrl;
    try {
      targetUrl = new URL(target);
    } catch {
      return textResponse("Invalid target URL.", 400);
    }

    if (
      targetUrl.protocol !== "https:" ||
      !ALLOWED_TARGET_HOSTS.has(targetUrl.hostname.toLowerCase())
    ) {
      return textResponse("Target URL is not allowed.", 400);
    }

    const token = (env.TELEGRAM_TOKEN || "").trim();
    const secret = (env.REDIRECTOR_SECRET || "").trim();
    if (!token || !secret) {
      console.error("Missing TELEGRAM_TOKEN or REDIRECTOR_SECRET Worker secret.");
      return textResponse("Redirector is not configured.", 500);
    }

    const signingValue = `${chatId}:${messageId}:${target}`;
    const signatureIsValid = await hasValidSignature(
      secret,
      signingValue,
      signature,
    );
    if (!signatureIsValid) {
      return textResponse("Invalid signature.", 403);
    }

    const trackingUrl = requestUrl.toString();

    try {
      const response = await fetch(
        `https://api.telegram.org/bot${token}/editMessageReplyMarkup`,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({
            chat_id: chatId,
            message_id: Number(messageId),
            reply_markup: {
              inline_keyboard: [
                [{ text: OPENED_BUTTON_TEXT, url: trackingUrl }],
              ],
            },
          }),
        },
      );

      if (!response.ok) {
        console.error(
          `Telegram button update failed: HTTP ${response.status} ${await response.text()}`,
        );
      } else {
        const payload = await response.json();
        if (!payload.ok) {
          console.error(
            `Telegram button update failed: ${payload.description || "unknown error"}`,
          );
        }
      }
    } catch (error) {
      console.error(`Telegram button update failed: ${error}`);
    }

    return Response.redirect(target, 302);
  },
};
