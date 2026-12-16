import asyncio
import hashlib
import os
import re
import sys
import time
import traceback
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
from telethon import TelegramClient, events
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from telethon.tl.types import MessageEntityTextUrl, KeyboardButtonUrl

URL_REGEX = re.compile(r"(?:https?://|www\.|(?:amzn|fktr|fkrt|myntr|bitli|spoo|ekaro|cutt|bit)\.[a-z]{2,}/)\S+", re.IGNORECASE)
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

SEEN_KEYS = {}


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
    extra_urls = []
    for ent in getattr(message, "entities", None) or []:
        if isinstance(ent, MessageEntityTextUrl) and ent.url:
            extra_urls.append(ent.url.strip())
    markup = getattr(message, "reply_markup", None)
    if markup and hasattr(markup, "rows"):
        for row in markup.rows:
            for btn in getattr(row, "buttons", None) or []:
                if isinstance(btn, KeyboardButtonUrl) and btn.url:
                    extra_urls.append(btn.url.strip())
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


async def start_health_server(port: int):
    async def handle_client(reader, writer):
        try:
            await reader.read(1024)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nOK")
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle_client, "0.0.0.0", port)
    print(f"Health server listening on port {port}", flush=True)
    async with server:
        await server.serve_forever()


async def main():
    if not API_ID or not API_HASH or not SESSION_STRING:
        print("ERROR: API_ID, API_HASH, or SESSION_STRING missing.", flush=True)
        sys.exit(1)

    raw_sources = parse_raw_sources(os.environ.get("SOURCE_CHATS", ""))
    if not raw_sources:
        print("ERROR: SOURCE_CHATS is empty.", flush=True)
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
    for src in raw_sources:
        try:
            ent = await client.get_entity(src)
        except Exception:
            ent = await client.get_entity(int(f"-100{src}")) if (isinstance(src, int) and src > 0) else None
        if ent:
            resolved_sources.append(ent)
            print(f"[READY] Watching: {getattr(ent, 'title', src)} ({ent.id})", flush=True)
        else:
            print(f"[WARN] Could not resolve {src}", flush=True)

    if not resolved_sources:
        print("ERROR: No SOURCE_CHATS resolved.", flush=True)
        sys.exit(1)

    print(f"Logged in as {me.first_name} ({me.id}) -> @{EARNKARO_BOT} | Dedup window: {DEDUP_TTL // 3600}h", flush=True)

    @client.on(events.NewMessage(chats=resolved_sources))
    async def on_source_deal(event):
        chat = await event.get_chat()
        print(f"[EVENT] From {getattr(chat, 'title', event.chat_id)}", flush=True)
        cleaned = attach_hidden_links(event.message, clean_text(event.raw_text or ""))
        if not cleaned or not URL_REGEX.search(cleaned):
            print("[SKIP] No deal URL found.", flush=True)
            return
        dup_key = find_duplicate_key(extract_dedup_keys(cleaned))
        if dup_key:
            print(f"[SKIP] Duplicate deal ({dup_key})", flush=True)
            return

        try:
            if event.message and event.message.photo and len(cleaned) <= 1024:
                await client.send_file(ek_entity, file=event.message.photo, caption=cleaned)
                print(f"[FORWARDED] Photo deal sent to @{EARNKARO_BOT}", flush=True)
            else:
                await client.send_message(ek_entity, cleaned, link_preview=False)
                print(f"[FORWARDED] Text deal sent to @{EARNKARO_BOT}", flush=True)
            await asyncio.sleep(1.5)
        except FloodWaitError as fw:
            print(f"[RATE LIMIT] Sleeping {fw.seconds}s", flush=True)
            await asyncio.sleep(fw.seconds + 1)
        except Exception as e:
            print(f"[ERROR] Forward failed: {e}", flush=True)

    port = int(os.environ.get("PORT", "10000"))
    await asyncio.gather(start_health_server(port), client.run_until_disconnected())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
