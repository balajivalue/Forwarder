import asyncio
import hashlib
import json
import os
import re
import sys
import time
import traceback
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
from aiohttp import web
from telethon import TelegramClient, events, utils
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession

URL_REGEX = re.compile(
    r"(?:https?://|www\.|(?:amzn|fktr|fkrt|myntr|bitli|spoo|ekaro|extp|clnk|wishlink|cutt|bit)\.[a-z]{2,}/)\S+",
    re.IGNORECASE,
)
ASIN_REGEX = re.compile(r"(?:amazon\.in|amzn\.in)/(?:[^?\s]+/)?(?:dp|gp/product|gp/aw/d|product-reviews)/([A-Z0-9]{10})", re.IGNORECASE)
COMPETITOR_TG_REGEX = re.compile(r"https?://(?:www\.)?(?:t\.me|telegram\.me)/\S+", re.IGNORECASE)
MENTION_REGEX = re.compile(r"(?<!\w)@([A-Za-z0-9_]{3,})")
ALLOWED_HANDLES = {"balajivaluezone", "shreebalaji1"}
KEEP_QUERY_KEYS = {"pid", "id", "sku", "productid", "itemid", "v"}
EMPTY_PROMO_REGEX = re.compile(
    r"(?im)^[\s👉👇🔗📢✅🔥💥•\-|:;]*"
    r"(?:join(?:\s+us|\s+now|\s+here|\s+channel)?|follow(?:\s+us)?|subscribe|channel|telegram|via|credit|shared\s+by)"
    r"[\s:;\-👉👇🔗📢•|]*$"
)

API_ID = int(os.environ.get("API_ID", "0").strip() or "0")
API_HASH = os.environ.get("API_HASH", "").strip()
SESSION_STRING = os.environ.get("SESSION_STRING", "").strip()
EARNKARO_BOT = os.environ.get("EARNKARO_BOT", "ekconverter1bot").strip().lstrip("@")
DEDUP_TTL = int(float(os.environ.get("DEDUP_HOURS", "6").strip() or "6") * 3600)
RAW_SECRET = os.environ.get("WEBHOOK_SECRET", "myaffiliatebot2026").strip()
WEBHOOK_SECRET = re.sub(r"[^A-Za-z0-9_-]", "", RAW_SECRET) or "myaffiliatebot2026"

SEEN_KEYS = {}
LAST_MSG_IDS = {}


def parse_raw_sources(raw: str):
    items = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if part.lstrip("-").isdigit():
            items.append(int(part))
        else:
            part = re.sub(r"^(https?://)?(www\.)?t\.me/", "", part, flags=re.IGNORECASE).strip("/")
            items.append(part if part.startswith("@") else f"@{part}")
    return items


def is_competitor_tg(url: str) -> bool:
    low = url.lower()
    return ("t.me/" in low or "telegram.me/" in low) and "balajivaluezone" not in low


def clean_text(text: str) -> str:
    text = COMPETITOR_TG_REGEX.sub(lambda m: "" if is_competitor_tg(m.group(0)) else m.group(0), text)
    text = MENTION_REGEX.sub(lambda m: f"@{m.group(1)}" if m.group(1).lower() in ALLOWED_HANDLES else "", text)
    text = EMPTY_PROMO_REGEX.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()


def attach_hidden_links(message, cleaned: str) -> str:
    if not message:
        return cleaned
    extra_urls = []
    for ent in getattr(message, "entities", None) or []:
        url = getattr(ent, "url", None)
        if isinstance(url, str) and url.strip():
            extra_urls.append(url.strip())
    markup = getattr(message, "reply_markup", None)
    for row in getattr(markup, "rows", None) or []:
        for btn in getattr(row, "buttons", None) or []:
            url = getattr(btn, "url", None)
            if isinstance(url, str) and url.strip():
                extra_urls.append(url.strip())
    for u in extra_urls:
        if not is_competitor_tg(u) and u not in cleaned:
            cleaned = f"{cleaned}\n{u}".strip()
    return cleaned


def extract_dedup_keys(cleaned: str) -> list:
    keys = []
    for raw_url in URL_REGEX.findall(cleaned):
        u = raw_url.rstrip(".,;:!?)\"'")
        asin_match = ASIN_REGEX.search(u)
        if asin_match:
            keys.append(f"asin:{asin_match.group(1).upper()}")
            continue
        parsed = urlparse(u if u.startswith("http") else f"https://{u}")
        host = parsed.netloc.lower().removeprefix("www.")
        qs = parse_qs(parsed.query)
        if "flipkart.com" in host and "pid" in qs and qs["pid"]:
            keys.append(f"fkpid:{qs['pid'][0].upper()}")
            continue
        kept_qs = urlencode(sorted((k.lower(), v[0]) for k, v in qs.items() if k.lower() in KEEP_QUERY_KEYS and v))
        keys.append(f"url:{urlunparse(('', host, parsed.path.rstrip('/'), '', kept_qs, ''))}")
    if not keys:
        keys.append("txt:" + hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16])
    return keys


def find_duplicate_key(keys: list):
    now = time.time()
    for k in [k for k, ts in SEEN_KEYS.items() if now - ts > DEDUP_TTL]:
        SEEN_KEYS.pop(k, None)
    for k in keys:
        if k in SEEN_KEYS:
            return k
    for k in keys:
        SEEN_KEYS[k] = now
    return None


async def forward_deal(client, ek_entity, raw_text: str, source_tag: str, message=None) -> str:
    cleaned = attach_hidden_links(message, clean_text(raw_text or ""))
    if not cleaned or not URL_REGEX.search(cleaned):
        print(f"[{source_tag}] Skipped: no deal URL found.", flush=True)
        return "skipped_no_url"
    dup_key = find_duplicate_key(extract_dedup_keys(cleaned))
    if dup_key:
        print(f"[{source_tag}] Skipped duplicate ({dup_key})", flush=True)
        return "duplicate_skipped"
    try:
        if message and getattr(message, "photo", None) and len(cleaned) <= 1024:
            await client.send_file(ek_entity, file=message.photo, caption=cleaned)
        else:
            await client.send_message(ek_entity, cleaned, link_preview=False)
        print(f"[{source_tag}] Forwarded to @{EARNKARO_BOT}", flush=True)
        await asyncio.sleep(1.5)
        return "forwarded"
    except FloodWaitError as fw:
        print(f"[RATE LIMIT] Sleeping {fw.seconds}s", flush=True)
        await asyncio.sleep(fw.seconds + 1)
        return "rate_limited"
    except Exception as e:
        print(f"[{source_tag} ERROR] {e}", flush=True)
        return f"error:{e}"


def pick_text_field(mapping) -> str:
    for key in ("text", "msg", "message", "notification", "body"):
        val = mapping.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


async def extract_webhook_params(request: web.Request):
    secret = request.query.get("secret", "").strip() or request.headers.get("X-Webhook-Secret", "").strip()
    text = pick_text_field(request.query)
    if request.method == "POST":
        ctype = (request.content_type or "").lower()
        if "form" in ctype:
            try:
                data = await request.post()
                secret = secret or str(data.get("secret") or "").strip()
                text = text or pick_text_field(data)
            except Exception:
                pass
        if not text:
            try:
                raw_body = (await request.text()).strip()
                if raw_body.startswith("{"):
                    try:
                        data = json.loads(raw_body)
                        if isinstance(data, dict):
                            secret = secret or str(data.get("secret") or "").strip()
                            text = pick_text_field(data)
                    except Exception:
                        text = raw_body
                elif raw_body:
                    text = raw_body
            except Exception:
                pass
    return secret, text


async def poll_channels(client, ek_entity, resolved_sources):
    while True:
        await asyncio.sleep(20)
        for ent in resolved_sources:
            try:
                last_id = LAST_MSG_IDS.get(ent.id, 0)
                msgs = await client.get_messages(ent, limit=5)
                for msg in reversed(msgs or []):
                    if msg.id > last_id:
                        LAST_MSG_IDS[ent.id] = max(LAST_MSG_IDS.get(ent.id, 0), msg.id)
                        print(f"[TG POLL] Post {msg.id} in {getattr(ent, 'title', ent.id)}", flush=True)
                        await forward_deal(client, ek_entity, msg.raw_text or "", "TELEGRAM", msg)
            except FloodWaitError as fw:
                await asyncio.sleep(fw.seconds + 1)
            except Exception as e:
                print(f"[POLL WARN] {getattr(ent, 'title', ent.id)}: {e}", flush=True)


async def main():
    if not API_ID or not API_HASH or not SESSION_STRING:
        print("ERROR: API_ID, API_HASH, or SESSION_STRING missing.", flush=True)
        sys.exit(1)

    client = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        print("ERROR: SESSION_STRING is invalid or revoked.", flush=True)
        sys.exit(1)

    me = await client.get_me()
    await client.get_dialogs()
    ek_entity = await client.get_entity(EARNKARO_BOT)

    resolved_sources = []
    for src in parse_raw_sources(os.environ.get("SOURCE_CHATS", "")):
        try:
            ent = await client.get_entity(src)
        except Exception:
            ent = await client.get_entity(int(f"-100{src}")) if (isinstance(src, int) and src > 0) else None
        if ent:
            resolved_sources.append(ent)
            latest = await client.get_messages(ent, limit=1)
            LAST_MSG_IDS[ent.id] = latest[0].id if latest else 0
            print(f"[READY] Watching: {getattr(ent, 'title', src)} ({ent.id})", flush=True)
        else:
            print(f"[WARN] Could not resolve {src}", flush=True)

    if resolved_sources:
        @client.on(events.NewMessage(chats=resolved_sources))
        @client.on(events.MessageEdited(chats=resolved_sources))
        async def on_tg_deal(event):
            if event.chat_id and event.message:
                raw_id, _ = utils.resolve_id(event.chat_id)
                LAST_MSG_IDS[raw_id] = max(LAST_MSG_IDS.get(raw_id, 0), event.message.id)
            chat = await event.get_chat()
            print(f"[TG EVENT] From {getattr(chat, 'title', event.chat_id)}", flush=True)
            await forward_deal(client, ek_entity, event.raw_text or "", "TELEGRAM", event.message)

        asyncio.create_task(poll_channels(client, ek_entity, resolved_sources))

    async def handle_health(request):
        return web.Response(text="OK", status=200)

    async def handle_whatsapp(request):
        secret, raw_text = await extract_webhook_params(request)
        print(f"[WA HIT] method={request.method} text_len={len(raw_text)}", flush=True)
        if WEBHOOK_SECRET and secret != WEBHOOK_SECRET:
            print("[WA REJECT] Invalid secret.", flush=True)
            return web.json_response({"ok": False, "error": "Invalid secret"}, status=403)
        if not raw_text:
            return web.json_response({"ok": False, "error": "Missing text"}, status=400)
        status = await forward_deal(client, ek_entity, raw_text, "WHATSAPP")
        return web.json_response({"ok": True, "status": status}, status=200)

    app = web.Application()
    app.router.add_get("/", handle_health)
    app.router.add_get("/health", handle_health)
    app.router.add_route("*", "/whatsapp", handle_whatsapp)

    port = int(os.environ.get("PORT", "10000"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()

    print(f"Unified server live on port {port} | {me.first_name} -> @{EARNKARO_BOT} | Dedup: {DEDUP_TTL // 3600}h", flush=True)
    await client.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
