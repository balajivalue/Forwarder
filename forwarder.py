import asyncio
from collections import deque
import hashlib
import os
import re
import sys
import time
import traceback
from telethon import TelegramClient, events
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession

URL_REGEX = re.compile(r"https?://\S+", re.IGNORECASE)
COMPETITOR_TG_REGEX = re.compile(r"https?://(?:www\.)?(?:t\.me|telegram\.me)/\S+", re.IGNORECASE)
MENTION_REGEX = re.compile(r"(?<!\w)@([A-Za-z0-9_]{3,})")
ALLOWED_HANDLES = {"balajivaluezone", "shreebalaji1"}
EMPTY_PROMO_REGEX = re.compile(
    r"(?im)^[\s👉👇🔗📢✅🔥💥•\-|:;]*"
    r"(?:join(?:\s+us|\s+now|\s+here|\s+channel)?|follow(?:\s+us)?|subscribe|channel|telegram|via|credit|shared\s+by)"
    r"[\s:;\-👉👇🔗📢•|]*$"
)

API_ID = int(os.environ.get("API_ID", "0").strip() or "0")
API_HASH = os.environ.get("API_HASH", "").strip()
SESSION_STRING = os.environ.get("SESSION_STRING", "").strip()
EARNKARO_BOT = os.environ.get("EARNKARO_BOT", "EarnKaro_bot").strip().lstrip("@")
DEST_CHANNEL = os.environ.get("DEST_CHANNEL", "@balajivaluezone").strip()
ADD_FOOTER = os.environ.get("APPEND_FOOTER", "false").strip().lower() == "true"
FOOTER_TEXT = "\n\n✅ Verified deal by balaji Value Zone. Kindly share the channel link with your groups: https://t.me/balajivaluezone"

SEEN_IN = {}
SEEN_OUT = {}
DEDUP_TTL = 1800
PENDING_PHOTOS = deque(maxlen=25)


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


def clean_text(text: str) -> str:
    text = COMPETITOR_TG_REGEX.sub(lambda m: m.group(0) if "balajivaluezone" in m.group(0).lower() else "", text)
    text = MENTION_REGEX.sub(lambda m: f"@{m.group(1)}" if m.group(1).lower() in ALLOWED_HANDLES else "", text)
    text = EMPTY_PROMO_REGEX.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()


def is_duplicate(cache: dict, text: str) -> bool:
    now = time.time()
    for k in [k for k, ts in cache.items() if now - ts > DEDUP_TTL]:
        cache.pop(k, None)
    digest = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    if digest in cache:
        return True
    cache[digest] = now
    return False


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
        print("ERROR: SESSION_STRING is invalid or revoked. Generate a fresh 353-char string.", flush=True)
        sys.exit(1)

    me = await client.get_me()
    await client.get_dialogs()

    ek_entity = await client.get_entity(EARNKARO_BOT)
    dest_entity = await client.get_entity(DEST_CHANNEL)

    resolved_sources = []
    for src in raw_sources:
        try:
            ent = await client.get_entity(src)
            resolved_sources.append(ent)
            print(f"[READY] Watching source: {getattr(ent, 'title', src)} ({ent.id})", flush=True)
        except Exception as e:
            print(f"[WARN] Could not resolve source {src}: {e}", flush=True)

    if not resolved_sources:
        print("ERROR: None of the SOURCE_CHATS could be resolved. Ensure the spare account joined them.", flush=True)
        sys.exit(1)

    print(f"Logged in as {me.first_name} ({me.id}) -> @{EARNKARO_BOT} ({ek_entity.id}) -> {DEST_CHANNEL}", flush=True)

    @client.on(events.NewMessage(chats=resolved_sources))
    async def on_source_deal(event):
        raw = event.raw_text or ""
        cleaned = clean_text(raw)
        if not cleaned or not URL_REGEX.search(cleaned):
            print("[SOURCE] Ignored message without http/https URL.", flush=True)
            return
        if is_duplicate(SEEN_IN, cleaned):
            print("[SOURCE] Skipped duplicate deal.", flush=True)
            return

        if event.message and event.message.photo:
            PENDING_PHOTOS.append((time.time(), event.message))

        try:
            await client.send_message(ek_entity, cleaned, link_preview=False)
            print(f"[SOURCE] Forwarded to @{EARNKARO_BOT}", flush=True)
            await asyncio.sleep(1.5)
        except FloodWaitError as fw:
            print(f"[RATE LIMIT] Sleeping {fw.seconds}s", flush=True)
            await asyncio.sleep(fw.seconds + 1)
        except Exception as e:
            print(f"[SOURCE ERROR] {e}", flush=True)

    async def process_earnkaro_reply(event):
        reply_text = clean_text(event.raw_text or "")
        print(f"[EARNKARO] Reply received: {reply_text[:80]}...", flush=True)
        if not reply_text or not URL_REGEX.search(reply_text):
            return
        if is_duplicate(SEEN_OUT, reply_text):
            return

        final_post = f"{reply_text}{FOOTER_TEXT}" if ADD_FOOTER else reply_text
        photo_msg = None
        now = time.time()
        while PENDING_PHOTOS:
            ts, candidate = PENDING_PHOTOS.popleft()
            if now - ts <= 45:
                photo_msg = candidate
                break

        try:
            if photo_msg and len(final_post) <= 1024:
                await client.send_file(dest_entity, file=photo_msg.photo, caption=final_post)
                print(f"[POSTED] Sent with photo to {DEST_CHANNEL}", flush=True)
            else:
                await client.send_message(dest_entity, final_post, link_preview=False)
                print(f"[POSTED] Sent text deal to {DEST_CHANNEL}", flush=True)
        except FloodWaitError as fw:
            await asyncio.sleep(fw.seconds + 1)
        except Exception as e:
            print(f"[POST ERROR] {e}", flush=True)

    @client.on(events.NewMessage(from_users=ek_entity.id))
    async def on_ek_new(event):
        await process_earnkaro_reply(event)

    @client.on(events.MessageEdited(from_users=ek_entity.id))
    async def on_ek_edit(event):
        await process_earnkaro_reply(event)

    port = int(os.environ.get("PORT", "10000"))
    await asyncio.gather(start_health_server(port), client.run_until_disconnected())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
