import asyncio
import hashlib
import html
import json
import os
import re
import sys
import time
import traceback
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlparse, urlunparse

import aiohttp
from aiohttp import web
from telethon import TelegramClient, events, utils
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from yarl import URL as YarlURL

URL_REGEX = re.compile(
    r"(?:https?://|www\.|(?:amzn|amazn|fktr|fkrt|myntr|myntra|ajiio|bitli|spoo|ekaro|extp|clnk|wishlink|cutt|bit)\.[a-z]{2,}/)\S+",
    re.IGNORECASE,
)
ASIN_REGEX = re.compile(
    r"(?:amazon\.[a-z.]+|amzn\.in)/(?:[^?\s]+/)?(?:dp|gp/product|gp/aw/d|gp/offer-listing|product-reviews|d)/([A-Z0-9]{10})(?=[/?#]|$)",
    re.IGNORECASE,
)
FK_ITM_REGEX = re.compile(r"/p/(itm[a-z0-9]+)", re.IGNORECASE)
MYNTRA_BUY_REGEX = re.compile(r"/(\d{6,10})/buy(?:/|$)", re.IGNORECASE)
MYNTRA_PATH_ID_REGEX = re.compile(r"/(?:product/|reviews/|p/)?(\d{6,10})(?:/|$)", re.IGNORECASE)
AJIO_ID_REGEX = re.compile(r"/p/([a-z0-9_]+)", re.IGNORECASE)
MEESHO_ID_REGEX = re.compile(r"/p/([a-z0-9]+)", re.IGNORECASE)
NUMERIC_P_REGEX = re.compile(r"/p/(\d{4,12})(?=[/?#]|$)", re.IGNORECASE)

EMBEDDED_TARGET_REGEX = re.compile(
    r"https?://(?:www\.|m\.)?(?:myntra\.com|amazon\.in|amzn\.in|flipkart\.com|shopsy\.in|ajio\.com|meesho\.com|nykaa\.com|croma\.com)[^\s\"'<>]+",
    re.IGNORECASE,
)
EMBEDDED_MYNTRA_SCHEME_REGEX = re.compile(
    r"myntra://[^\s\"'<>]{0,140}?/(\d{6,10})(?=/|\?|&|$)",
    re.IGNORECASE,
)
META_REFRESH_REGEX = re.compile(
    r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\']?[^"\']*?url=([^"\'>\s;]+)',
    re.IGNORECASE,
)
JS_REDIRECT_REGEX = re.compile(
    r'(?:(?:window\.|document\.)?location(?:\.href|\.replace|\.assign)?)\s*(?:=|\()\s*["\']([^"\']+)["\']',
    re.IGNORECASE,
)

COMPETITOR_TG_REGEX = re.compile(r"https?://(?:www\.)?(?:t\.me|telegram\.me)/\S+", re.IGNORECASE)
MENTION_REGEX = re.compile(r"(?<!\w)@(?!(?:rs|inr)\d+\b)([A-Za-z][A-Za-z0-9_]{3,})", re.IGNORECASE)

ALLOWED_HANDLES = {"balajivaluezone", "shreebalaji1"}
KEEP_QUERY_KEYS = {"pid", "id", "sku", "productid", "itemid", "v", "asin", "styleid"}
WRAPPER_QUERY_KEYS = (
    "dl", "url", "u", "ulp", "redirect", "redirect_url", "redirect_uri",
    "target", "r", "dest", "destination", "mpre", "link", "go", "to", "next",
    "af_web_dp", "af_dp", "deep_link_value", "landing",
)
STORE_HOSTS = ("amazon.", "flipkart.", "shopsy.", "myntra.", "ajio.", "meesho.", "nykaa.", "croma.")
SHORTENER_HOSTS = (
    "myntr.", "linkredirect.", "bitli.", "ekaro.", "fktr.", "fkrt.",
    "clnk.", "extp.", "spoo.", "wishlink.", "cutt.ly", "bit.ly", "amzn.to",
)
WA_SKIP_DOMAINS = (
    "t.me", "telegram.me", "wa.me", "whatsapp.com", "youtube.com", "youtu.be",
    "instagram.com", "facebook.com", "fb.com", "x.com", "twitter.com",
)
STRONG_KEY_PREFIXES = ("asin:", "fkpid:", "fkitm:", "myntra:", "ajio:", "meesho:", "nykaa:", "croma:")
EMPTY_PROMO_REGEX = re.compile(
    r"(?im)^[\s👉👇🔗📢✅🔥💥•\-|:;]*"
    r"(?:join(?:\s+us|\s+now|\s+here|\s+channel)?|follow(?:\s+us)?|subscribe|channel|telegram|via|credit|shared\s+by)"
    r"[\s:;\-👉👇🔗📢•|]*$"
)

API_ID = int(os.environ.get("API_ID", "0").strip() or "0")
API_HASH = os.environ.get("API_HASH", "").strip()
SESSION_STRING = os.environ.get("SESSION_STRING", "").strip()
EARNKARO_BOT = os.environ.get("EARNKARO_BOT", "ekconverter1bot").strip().lstrip("@")
RAW_TARGET_CHANNEL = os.environ.get("TARGET_CHANNEL", "balajivaluezone").strip()
DEDUP_TTL = int(float(os.environ.get("DEDUP_HOURS", "24").strip() or "24") * 3600)
RAW_SECRET = os.environ.get("WEBHOOK_SECRET", "myaffiliatebot2026").strip()
WEBHOOK_SECRET = re.sub(r"[^A-Za-z0-9_-]", "", RAW_SECRET) or "myaffiliatebot2026"

# MacroDroid outbound webhook (converted deals from TARGET_CHANNEL -> WhatsApp Channel)
_raw_macro_url = os.environ.get("MACRODROID_WEBHOOK_URL", "").strip().strip('"').strip("'")
MACRODROID_WEBHOOK_URL = _raw_macro_url.split("?", 1)[0].strip() if _raw_macro_url else ""
WA_MIN_GAP_SECONDS = max(5, int(float(os.environ.get("WA_MIN_GAP_SECONDS", "15").strip() or "15")))
WA_POLL_SECONDS = max(10, int(float(os.environ.get("WA_POLL_SECONDS", "20").strip() or "20")))
WA_DEDUP_SECONDS = int(float(os.environ.get("WA_DEDUP_MINUTES", "30").strip() or "30") * 60)
WA_MAX_CHARS = max(250, int(os.environ.get("WA_MAX_CHARS", "1200").strip() or "1200"))
WA_FOOTER = os.environ.get("WA_FOOTER", "").strip()
WA_PARAM_NAME = os.environ.get("WA_PARAM_NAME", "text").strip() or "text"

HEADER_POOL = (
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
    },
    {
        "User-Agent": "TelegramBot (like TwitterBot)",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    },
    {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 14; Mobile) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    },
)

DEDUP_LOCK = asyncio.Lock()
SEEN_KEYS = {}
SEEN_POSTS = {}
INFLIGHT_POSTS = set()
EXPAND_CACHE = {}
LAST_MSG_IDS = {}

# WhatsApp outbound state (strictly converted posts from TARGET_CHANNEL)
WA_LOCK = asyncio.Lock()
WA_SENT_MSG_IDS = {}
WA_SENT_HASHES = {}
WA_LAST_MSG_ID = 0
WA_LAST_SEND_TS = 0.0
WA_QUEUE = None


def parse_target_channel(raw: str):
    val = (raw or "").strip()
    if not val:
        return ""
    if val.lstrip("-").isdigit():
        return int(val)
    val = re.sub(r"^(https?://)?(www\.)?t\.me/", "", val, flags=re.IGNORECASE).strip("/")
    return val.lstrip("@")


TARGET_CHANNEL = parse_target_channel(RAW_TARGET_CHANNEL)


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


def host_matches(host: str, domains) -> bool:
    h = host.lower().strip(".")
    return any(h == d or h.endswith("." + d) for d in domains)


def is_competitor_tg(url: str) -> bool:
    low = url.lower()
    return ("t.me/" in low or "telegram.me/" in low) and "balajivaluezone" not in low


def is_wa_deal_url(url: str) -> bool:
    normalized = clean_matched_url(url)
    host = urlparse(normalized).netloc.lower()
    if not host:
        return False
    return not host_matches(host, WA_SKIP_DOMAINS)


def has_wa_deal_url(text: str) -> bool:
    return any(is_wa_deal_url(m) for m in URL_REGEX.findall(text or ""))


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


def expand_entities_to_plain_urls(text: str, entities) -> str:
    """Inline hidden Telegram text hyperlinks (MessageEntityTextUrl) using UTF-16 offsets."""
    if not text or not entities:
        return text or ""
    raw_u16 = text.encode("utf-16-le")
    total_units = len(raw_u16) // 2
    replacements = []
    for ent in entities:
        url = getattr(ent, "url", None)
        if not isinstance(url, str) or not url.strip():
            continue
        url = url.strip()
        if is_competitor_tg(url):
            continue
        offset = getattr(ent, "offset", None)
        length = getattr(ent, "length", None)
        if not isinstance(offset, int) or not isinstance(length, int) or length <= 0:
            continue
        start = max(0, min(offset, total_units))
        end = max(start, min(offset + length, total_units))
        anchor = raw_u16[start * 2:end * 2].decode("utf-16-le", errors="ignore")
        if anchor.strip().rstrip("/") == url.rstrip("/"):
            continue
        if url in anchor:
            continue
        replacement = f"{anchor.strip()}: {url}" if anchor.strip() else url
        replacements.append((start, end, replacement))

    if not replacements:
        return text

    # Apply from end to start so earlier UTF-16 offsets stay valid
    buf = bytearray(raw_u16)
    seen_spans = set()
    for start, end, rep in sorted(replacements, key=lambda x: (x[0], x[1]), reverse=True):
        if (start, end) in seen_spans:
            continue
        seen_spans.add((start, end))
        buf[start * 2:end * 2] = rep.encode("utf-16-le")
    return buf.decode("utf-16-le", errors="ignore")


def truncate_for_webhook(text: str, max_chars: int = WA_MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    deal_urls = []
    for raw in URL_REGEX.findall(text):
        u = clean_matched_url(raw)
        if is_wa_deal_url(u) and u not in deal_urls:
            deal_urls.append(u)
    tail = ("\n\n" + "\n".join(deal_urls[:2])) if deal_urls else ""
    budget = max(120, max_chars - len(tail) - 4)
    head = text[:budget].rsplit("\n", 1)[0].strip() or text[:budget].rstrip()
    # Avoid duplicating links already visible inside head
    missing_urls = [u for u in deal_urls[:2] if u not in head]
    if missing_urls:
        return f"{head}...\n\n" + "\n".join(missing_urls)
    return f"{head}..."


def build_wa_text(message) -> str:
    """Convert a posted Telegram deal message into clean plain text with visible URLs for WhatsApp."""
    if not message:
        return ""
    raw = getattr(message, "raw_text", None) or getattr(message, "message", None) or ""
    entities = getattr(message, "entities", None) or []
    expanded = expand_entities_to_plain_urls(raw, entities)

    # Include any URL inline buttons (reaction vote buttons have no .url and are ignored)
    markup = getattr(message, "reply_markup", None)
    for row in getattr(markup, "rows", None) or []:
        for btn in getattr(row, "buttons", None) or []:
            btn_url = getattr(btn, "url", None)
            if isinstance(btn_url, str) and btn_url.strip():
                u = btn_url.strip()
                if not is_competitor_tg(u) and u not in expanded:
                    label = (getattr(btn, "text", None) or "").strip()
                    expanded = f"{expanded}\n{label}: {u}".strip() if label else f"{expanded}\n{u}".strip()

    cleaned = clean_text(expanded)
    if not cleaned or not has_wa_deal_url(cleaned):
        return ""

    if WA_FOOTER and WA_FOOTER.lower() not in cleaned.lower():
        cleaned = f"{cleaned}\n\n{WA_FOOTER}".strip()

    return truncate_for_webhook(cleaned, WA_MAX_CHARS)


def build_macrodroid_url(base_url: str, text: str) -> str:
    """Encode query param with %20 (RFC 3986) rather than '+' so MacroDroid decodes spaces cleanly."""
    clean_base = (base_url or "").strip().strip('"').strip("'").split("?", 1)[0].strip()
    if not clean_base.lower().startswith(("http://", "https://")):
        return ""
    encoded_val = quote(text, safe="")
    encoded_key = quote(WA_PARAM_NAME, safe="")
    return f"{clean_base}?{encoded_key}={encoded_val}"


def clean_matched_url(raw_url: str) -> str:
    u = raw_url.strip().rstrip(".,;:!?)\"'>]")
    return u if u.lower().startswith(("http://", "https://")) else f"https://{u}"


def safe_multi_unquote(val: str) -> str:
    cur = val.strip()
    for _ in range(3):
        nxt = unquote(cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def canonical_key_from_url(url: str, skip_generic: bool = False) -> str:
    if not url:
        return ""
    if url.lower().startswith("myntra://"):
        sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(url)
        if sm:
            return f"myntra:{sm.group(1)}"
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.").removeprefix("m.")
    if not host:
        return ""
    qs_low = {k.lower(): v for k, v in parse_qs(parsed.query).items()}

    asin_match = ASIN_REGEX.search(url)
    if asin_match:
        return f"asin:{asin_match.group(1).upper()}"
    if "amazon." in host and "asin" in qs_low and qs_low["asin"]:
        candidate = qs_low["asin"][0].strip().upper()
        if re.fullmatch(r"[A-Z0-9]{10}", candidate):
            return f"asin:{candidate}"

    if "flipkart." in host or "shopsy." in host:
        if "pid" in qs_low and qs_low["pid"]:
            return f"fkpid:{qs_low['pid'][0].strip().upper()}"
        itm = FK_ITM_REGEX.search(parsed.path)
        if itm:
            return f"fkitm:{itm.group(1).lower()}"

    if "myntra." in host:
        mid = MYNTRA_BUY_REGEX.search(parsed.path) or MYNTRA_PATH_ID_REGEX.search(parsed.path)
        if mid:
            return f"myntra:{mid.group(1)}"
        for qk in ("styleid", "productid", "id", "sku"):
            vals = qs_low.get(qk)
            if vals and re.fullmatch(r"\d{6,10}", vals[0].strip()):
                return f"myntra:{vals[0].strip()}"

    if "ajio." in host:
        aid = AJIO_ID_REGEX.search(parsed.path)
        if aid:
            return f"ajio:{aid.group(1).lower()}"

    if "meesho." in host:
        meid = MEESHO_ID_REGEX.search(parsed.path)
        if meid:
            return f"meesho:{meid.group(1).lower()}"

    if "nykaa." in host:
        nid = NUMERIC_P_REGEX.search(parsed.path)
        if nid:
            return f"nykaa:{nid.group(1)}"

    if "croma." in host:
        cid = NUMERIC_P_REGEX.search(parsed.path)
        if cid:
            return f"croma:{cid.group(1)}"

    path = parsed.path.rstrip("/")
    kept_qs = urlencode(
        sorted((k, v[0]) for k, v in qs_low.items() if k in KEEP_QUERY_KEYS and v)
    )
    if skip_generic and not path and not kept_qs:
        return ""
    return f"url:{urlunparse(('', host, path, '', kept_qs, ''))}"


def is_strong_key(key: str) -> bool:
    return key.startswith(STRONG_KEY_PREFIXES)


def unwrap_query_redirect(url: str):
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    qs_low = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
    for k in WRAPPER_QUERY_KEYS:
        vals = qs_low.get(k)
        if not vals:
            continue
        candidate = safe_multi_unquote(vals[0])
        if candidate.lower().startswith(("http://", "https://")):
            cand_host = urlparse(candidate).netloc.lower().removeprefix("www.")
            if cand_host and cand_host != host:
                return candidate
        if candidate.lower().startswith("myntra://"):
            sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(candidate)
            if sm:
                return f"https://www.myntra.com/{sm.group(1)}/buy"
    return None


def find_embedded_strong_url(body: str):
    cleaned_body = html.unescape(body.replace(r"\/", "/"))
    for text_variant in (cleaned_body, safe_multi_unquote(cleaned_body)):
        for m in EMBEDDED_TARGET_REGEX.finditer(text_variant):
            cand = m.group(0).rstrip(".,;:!?)\"'>]")
            k = canonical_key_from_url(cand, skip_generic=True)
            if is_strong_key(k):
                return cand
        sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(text_variant)
        if sm:
            return f"https://www.myntra.com/{sm.group(1)}/buy"
    return None


async def expand_url(http_session: aiohttp.ClientSession, start_url: str) -> str:
    now = time.time()
    cached = EXPAND_CACHE.get(start_url)
    if cached and (now - cached[1]) < DEDUP_TTL:
        return cached[0]

    current = start_url
    visited = set()
    deadline = time.monotonic() + 15.0
    last_status = None
    header_idx = 0

    for _ in range(12):
        if time.monotonic() >= deadline or current in visited:
            break
        visited.add(current)

        if is_strong_key(canonical_key_from_url(current)):
            break

        unwrapped = unwrap_query_redirect(current)
        if unwrapped and unwrapped not in visited:
            current = unwrapped
            continue

        if current.lower().startswith("myntra://"):
            sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(current)
            if sm:
                current = f"https://www.myntra.com/{sm.group(1)}/buy"
            break

        headers = HEADER_POOL[header_idx % len(HEADER_POOL)]
        try:
            async with http_session.get(
                current, allow_redirects=False, headers=headers
            ) as resp:
                last_status = resp.status
                if resp.status in (301, 302, 303, 307, 308):
                    loc = (resp.headers.get("Location") or "").strip()
                    if not loc:
                        break
                    if loc.lower().startswith("intent://"):
                        fb = re.search(r"S\.browser_fallback_url=([^;]+)", loc)
                        if fb:
                            loc = safe_multi_unquote(fb.group(1))
                        else:
                            loc = "https://" + loc[len("intent://"):].split("#", 1)[0]
                    elif loc.lower().startswith("myntra://"):
                        sm = EMBEDDED_MYNTRA_SCHEME_REGEX.search(loc)
                        if sm:
                            current = f"https://www.myntra.com/{sm.group(1)}/buy"
                        break
                    current = urljoin(current, loc)
                    continue

                if resp.status in (403, 406, 429) and header_idx + 1 < len(HEADER_POOL):
                    header_idx += 1
                    visited.discard(current)
                    continue

                ctype = (resp.headers.get("Content-Type") or "").lower()
                host = urlparse(current).netloc.lower()
                if (
                    resp.status == 200
                    and ("text/html" in ctype or "text/plain" in ctype or not ctype)
                    and not any(s in host for s in STORE_HOSTS)
                ):
                    chunk = await resp.content.read(65536)
                    body = chunk.decode("utf-8", errors="ignore")

                    embedded = find_embedded_strong_url(body)
                    if embedded:
                        current = embedded
                        break

                    unesc = html.unescape(body.replace(r"\/", "/"))
                    m = META_REFRESH_REGEX.search(unesc) or JS_REDIRECT_REGEX.search(unesc)
                    if m:
                        target = m.group(1).strip()
                        if not target.lower().startswith(("javascript:", "mailto:", "about:", "#")):
                            next_url = urljoin(current, target)
                            if next_url not in visited:
                                current = next_url
                                continue
                break
        except Exception as e:
            last_status = type(e).__name__
            break

    final_key = canonical_key_from_url(current, skip_generic=True)
    if is_strong_key(final_key):
        if len(EXPAND_CACHE) > 2000:
            for k in list(EXPAND_CACHE.keys())[:500]:
                EXPAND_CACHE.pop(k, None)
        EXPAND_CACHE[start_url] = (current, now)
    elif any(s in start_url.lower() for s in SHORTENER_HOSTS):
        print(
            f"[EXPAND WARN] {start_url} -> {current} (status={last_status}, key={final_key})",
            flush=True,
        )
    return current


async def extract_dedup_keys_async(http_session: aiohttp.ClientSession, cleaned: str) -> list:
    raw_matches = URL_REGEX.findall(cleaned)
    keys = []
    seen_local = set()

    def add_key(k: str):
        if k and k not in seen_local:
            seen_local.add(k)
            keys.append(k)

    for raw in raw_matches:
        start_url = clean_matched_url(raw)
        if is_competitor_tg(start_url):
            continue
        raw_key = canonical_key_from_url(start_url, skip_generic=True)
        final_url = await expand_url(http_session, start_url)
        final_key = canonical_key_from_url(final_url, skip_generic=True)
        if final_key:
            add_key(final_key)
        if raw_key and raw_key != final_key:
            add_key(raw_key)

    if not keys:
        keys.append("txt:" + hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16])
    return keys


def prune_expired(now: float):
    cutoff = now - DEDUP_TTL
    for store in (SEEN_KEYS, SEEN_POSTS):
        for k in [k for k, ts in store.items() if ts < cutoff]:
            store.pop(k, None)
    for k in [k for k, val in EXPAND_CACHE.items() if val[1] < cutoff]:
        EXPAND_CACHE.pop(k, None)

    wa_cutoff = now - WA_DEDUP_SECONDS
    for k in [k for k, ts in WA_SENT_HASHES.items() if ts < wa_cutoff]:
        WA_SENT_HASHES.pop(k, None)
    id_cutoff = now - DEDUP_TTL
    for k in [k for k, ts in WA_SENT_MSG_IDS.items() if ts < id_cutoff]:
        WA_SENT_MSG_IDS.pop(k, None)


def get_post_key(message, chat_id_override=None):
    if not message:
        return None
    msg_id = getattr(message, "id", None)
    if msg_id is None:
        return None
    cid = chat_id_override
    if cid is None:
        cid = getattr(message, "chat_id", None)
    if cid is None:
        return None
    raw_id, _ = utils.resolve_id(cid)
    return (raw_id, msg_id)


async def send_macrodroid_webhook(http_session: aiohttp.ClientSession, wa_text: str, tag: str = "WA OUT"):
    full_url = build_macrodroid_url(MACRODROID_WEBHOOK_URL, wa_text)
    if not full_url:
        return False, "macrodroid_url_missing_or_invalid"
    try:
        req_timeout = aiohttp.ClientTimeout(total=15, connect=5)
        async with http_session.get(YarlURL(full_url, encoded=True), timeout=req_timeout) as resp:
            body = (await resp.text())[:160].replace("\n", " ")
            if 200 <= resp.status < 300:
                print(f"[{tag}] Sent to MacroDroid (HTTP {resp.status}, len={len(wa_text)})", flush=True)
                return True, f"http_200:{body}"
            print(f"[{tag} ERROR] MacroDroid HTTP {resp.status}: {body}", flush=True)
            return False, f"http_{resp.status}:{body}"
    except Exception as e:
        print(f"[{tag} ERROR] {type(e).__name__}: {e}", flush=True)
        return False, f"error:{type(e).__name__}:{e}"


async def enqueue_converted_post_for_wa(message, source_label: str = "WA QUEUE"):
    """Queue a newly published deal post from TARGET_CHANNEL for MacroDroid -> WhatsApp Channel."""
    global WA_LAST_MSG_ID
    if not MACRODROID_WEBHOOK_URL or WA_QUEUE is None or not message:
        return "disabled"

    msg_id = getattr(message, "id", None)
    if msg_id is None:
        return "no_msg_id"

    WA_LAST_MSG_ID = max(WA_LAST_MSG_ID, msg_id)
    wa_text = build_wa_text(message)
    if not wa_text:
        print(f"[{source_label}] Skipped post {msg_id}: no deal URL (announcement/media-only).", flush=True)
        return "skipped_non_deal"

    digest = hashlib.sha256(wa_text.strip().encode("utf-8")).hexdigest()
    now = time.time()
    async with WA_LOCK:
        prune_expired(now)
        if msg_id in WA_SENT_MSG_IDS:
            return "duplicate_msg_id"
        if digest in WA_SENT_HASHES:
            WA_SENT_MSG_IDS[msg_id] = now
            print(f"[{source_label}] Skipped duplicate post {msg_id} (same text/link).", flush=True)
            return "duplicate_content"
        if WA_QUEUE.full():
            print(f"[{source_label} WARN] Queue full; skipped post {msg_id}.", flush=True)
            return "queue_full"
        WA_SENT_MSG_IDS[msg_id] = now
        WA_SENT_HASHES[digest] = now
        WA_LAST_MSG_ID = max(WA_LAST_MSG_ID, msg_id)
        await WA_QUEUE.put((msg_id, wa_text))
        print(f"[{source_label}] Queued converted post {msg_id} (len={len(wa_text)}, q={WA_QUEUE.qsize()})", flush=True)
        return "queued"


async def whatsapp_sender_worker(http_session: aiohttp.ClientSession):
    """Drains WA_QUEUE strictly one post at a time so MacroDroid finishes tapping Send cleanly."""
    global WA_LAST_SEND_TS
    while True:
        msg_id, wa_text = await WA_QUEUE.get()
        try:
            elapsed = time.monotonic() - WA_LAST_SEND_TS
            if WA_LAST_SEND_TS > 0 and elapsed < WA_MIN_GAP_SECONDS:
                wait_for = WA_MIN_GAP_SECONDS - elapsed
                print(f"[WA OUT] Waiting {wait_for:.1f}s cooldown before post {msg_id}", flush=True)
                await asyncio.sleep(wait_for)
            ok, _ = await send_macrodroid_webhook(http_session, wa_text, tag=f"WA OUT #{msg_id}")
            WA_LAST_SEND_TS = time.monotonic()
            if not ok:
                # Keep WA_SENT_MSG_IDS marked so we don't spam-retry a broken webhook infinitely
                print(f"[WA OUT #{msg_id}] Failed; check MACRODROID_WEBHOOK_URL or spare phone.", flush=True)
        except Exception as e:
            print(f"[WA WORKER ERROR] {e}", flush=True)
        finally:
            WA_QUEUE.task_done()


async def poll_target_channel_for_wa(client, target_entity):
    """Backup poller in case Telethon delays push updates for new posts in TARGET_CHANNEL."""
    global WA_LAST_MSG_ID
    while True:
        await asyncio.sleep(WA_POLL_SECONDS)
        try:
            msgs = await client.get_messages(target_entity, limit=8)
            for msg in reversed(msgs or []):
                if msg.id > WA_LAST_MSG_ID:
                    WA_LAST_MSG_ID = msg.id
                    await enqueue_converted_post_for_wa(msg, source_label="BVZ POLL")
        except FloodWaitError as fw:
            await asyncio.sleep(fw.seconds + 1)
        except Exception as e:
            print(f"[BVZ POLL WARN] {e}", flush=True)


async def warmup_seen_keys(client, http_session, ek_entity, target_entity=None):
    cutoff_ts = time.time() - DEDUP_TTL
    sem = asyncio.Semaphore(5)
    targets = [(ek_entity, True, f"@{EARNKARO_BOT}")]
    if target_entity is not None:
        targets.append((target_entity, False, f"@{getattr(target_entity, 'username', None) or TARGET_CHANNEL}"))

    async def process_msg(msg):
        async with sem:
            cleaned = attach_hidden_links(msg, clean_text(msg.raw_text or ""))
            if not cleaned or not URL_REGEX.search(cleaned):
                return 0
            keys = await extract_dedup_keys_async(http_session, cleaned)
            msg_ts = msg.date.timestamp() if getattr(msg, "date", None) else time.time()
            async with DEDUP_LOCK:
                for k in keys:
                    if k not in SEEN_KEYS or msg_ts > SEEN_KEYS[k]:
                        SEEN_KEYS[k] = msg_ts
            return len(keys)

    for ent, outgoing_only, label in targets:
        try:
            msgs = await client.get_messages(ent, limit=60)
            tasks = []
            for m in msgs or []:
                if outgoing_only and not getattr(m, "out", False):
                    continue
                if getattr(m, "date", None) and m.date.timestamp() < cutoff_ts:
                    continue
                tasks.append(process_msg(m))
            if tasks:
                counts = await asyncio.gather(*tasks, return_exceptions=True)
                loaded = sum(1 for c in counts if isinstance(c, int) and c > 0)
                print(f"[WARMUP] Loaded {loaded} recent posts from {label}", flush=True)
            else:
                print(f"[WARMUP] No recent posts found in {label}", flush=True)
        except Exception as e:
            print(f"[WARMUP WARN] {label}: {e}", flush=True)


async def forward_deal(
    client, http_session, ek_entity, raw_text: str, source_tag: str, message=None, chat_id_override=None
) -> str:
    cleaned = attach_hidden_links(message, clean_text(raw_text or ""))
    if not cleaned or not URL_REGEX.search(cleaned):
        print(f"[{source_tag}] Skipped: no deal URL found.", flush=True)
        return "skipped_no_url"

    post_key = get_post_key(message, chat_id_override)
    now = time.time()
    if post_key:
        async with DEDUP_LOCK:
            prune_expired(now)
            if post_key in SEEN_POSTS or post_key in INFLIGHT_POSTS:
                print(f"[{source_tag}] Skipped duplicate (post:{post_key[0]}:{post_key[1]})", flush=True)
                return "duplicate_skipped"
            INFLIGHT_POSTS.add(post_key)

    added_keys = []
    sent_ok = False
    try:
        keys = await extract_dedup_keys_async(http_session, cleaned)
        now = time.time()
        async with DEDUP_LOCK:
            prune_expired(now)
            dup_key = next((k for k in keys if k in SEEN_KEYS), None)
            if dup_key:
                if post_key:
                    SEEN_POSTS[post_key] = now
                print(f"[{source_tag}] Skipped duplicate ({dup_key})", flush=True)
                return "duplicate_skipped"
            for k in keys:
                SEEN_KEYS[k] = now
                added_keys.append(k)

        if message and getattr(message, "photo", None) and len(cleaned) <= 1024:
            await client.send_file(ek_entity, file=message.photo, caption=cleaned)
        else:
            await client.send_message(ek_entity, cleaned, link_preview=False)
        sent_ok = True
        if post_key:
            async with DEDUP_LOCK:
                SEEN_POSTS[post_key] = time.time()
        print(f"[{source_tag}] Forwarded to @{EARNKARO_BOT} ({keys[0]})", flush=True)
        await asyncio.sleep(1.5)
        return "forwarded"
    except FloodWaitError as fw:
        print(f"[RATE LIMIT] Sleeping {fw.seconds}s", flush=True)
        await asyncio.sleep(fw.seconds + 1)
        return "rate_limited"
    except Exception as e:
        print(f"[{source_tag} ERROR] {e}", flush=True)
        return f"error:{e}"
    finally:
        async with DEDUP_LOCK:
            if post_key:
                INFLIGHT_POSTS.discard(post_key)
            if not sent_ok and added_keys:
                for k in added_keys:
                    SEEN_KEYS.pop(k, None)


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
                            if not text and isinstance(data.get("query"), dict):
                                text = pick_text_field(data["query"])
                    except Exception:
                        text = raw_body
                elif raw_body:
                    text = raw_body
            except Exception:
                pass
    return secret, text


async def poll_channels(client, http_session, ek_entity, resolved_sources):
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
                        await forward_deal(
                            client, http_session, ek_entity, msg.raw_text or "", "TELEGRAM", msg, ent.id
                        )
            except FloodWaitError as fw:
                await asyncio.sleep(fw.seconds + 1)
            except Exception as e:
                print(f"[POLL WARN] {getattr(ent, 'title', ent.id)}: {e}", flush=True)


async def main():
    global WA_LAST_MSG_ID, WA_QUEUE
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

    target_entity = None
    if TARGET_CHANNEL:
        try:
            target_entity = await client.get_entity(TARGET_CHANNEL)
        except Exception as e:
            print(f"[WARN] Could not resolve TARGET_CHANNEL ({TARGET_CHANNEL}): {e}", flush=True)
    target_raw_id = utils.resolve_id(target_entity.id)[0] if target_entity else None

    timeout = aiohttp.ClientTimeout(total=6, connect=3)
    connector = aiohttp.TCPConnector(limit=10)
    http_session = aiohttp.ClientSession(timeout=timeout, connector=connector)
    WA_QUEUE = asyncio.Queue(maxsize=50)

    runner = None
    try:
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
            status = await forward_deal(client, http_session, ek_entity, raw_text, "WHATSAPP")
            return web.json_response({"ok": True, "status": status}, status=200)

        async def handle_test_wa(request):
            secret, custom_text = await extract_webhook_params(request)
            if WEBHOOK_SECRET and secret != WEBHOOK_SECRET:
                return web.json_response({"ok": False, "error": "Invalid secret"}, status=403)
            if not MACRODROID_WEBHOOK_URL:
                return web.json_response(
                    {"ok": False, "error": "MACRODROID_WEBHOOK_URL is not set in Render."},
                    status=400,
                )
            test_msg = custom_text or "Test deal from Balaji Value Zone (Render -> MacroDroid) https://t.me/balajivaluezone"
            ok, detail = await send_macrodroid_webhook(http_session, test_msg, tag="TEST WA")
            return web.json_response({"ok": ok, "detail": detail}, status=200 if ok else 502)

        app = web.Application()
        app.router.add_get("/", handle_health)
        app.router.add_get("/health", handle_health)
        app.router.add_route("*", "/whatsapp", handle_whatsapp)
        app.router.add_route("*", "/test-wa", handle_test_wa)

        port = int(os.environ.get("PORT", "10000"))
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port).start()

        await warmup_seen_keys(client, http_session, ek_entity, target_entity=target_entity)

        # Watch TARGET_CHANNEL (@balajivaluezone) strictly for NEW converted posts -> WhatsApp Channel
        if target_entity and MACRODROID_WEBHOOK_URL:
            latest_tgt = await client.get_messages(target_entity, limit=1)
            WA_LAST_MSG_ID = latest_tgt[0].id if latest_tgt else 0
            print(
                f"[WA WATCH] Watching {getattr(target_entity, 'title', TARGET_CHANNEL)} ({target_entity.id}) "
                f"from msg>{WA_LAST_MSG_ID} -> MacroDroid (gap={WA_MIN_GAP_SECONDS}s)",
                flush=True,
            )

            @client.on(events.NewMessage(chats=[target_entity]))
            async def on_target_post(event):
                if not event.message:
                    return
                await enqueue_converted_post_for_wa(event.message, source_label="BVZ EVENT")

            asyncio.create_task(whatsapp_sender_worker(http_session))
            asyncio.create_task(poll_target_channel_for_wa(client, target_entity))
        elif not MACRODROID_WEBHOOK_URL:
            print("[WA WATCH] Disabled (MACRODROID_WEBHOOK_URL not set).", flush=True)
        else:
            print("[WA WATCH] Disabled (TARGET_CHANNEL could not be resolved).", flush=True)

        # Watch SOURCE_CHATS -> EarnKaro bot (raw -> converter)
        resolved_sources = []
        for src in parse_raw_sources(os.environ.get("SOURCE_CHATS", "")):
            ent = None
            last_err = None
            try:
                ent = await client.get_entity(src)
            except Exception as e:
                last_err = e
                if isinstance(src, int) and src > 0:
                    try:
                        ent = await client.get_entity(int(f"-100{src}"))
                    except Exception as e2:
                        last_err = e2
            if ent:
                if target_raw_id and utils.resolve_id(ent.id)[0] == target_raw_id:
                    print(f"[SKIP] Refusing to watch TARGET_CHANNEL as a source ({src}).", flush=True)
                    continue
                resolved_sources.append(ent)
                latest = await client.get_messages(ent, limit=1)
                LAST_MSG_IDS[ent.id] = latest[0].id if latest else 0
                print(f"[READY] Watching source: {getattr(ent, 'title', src)} ({ent.id})", flush=True)
            else:
                print(f"[WARN] Could not resolve {src}: {last_err}", flush=True)

        if resolved_sources:
            @client.on(events.NewMessage(chats=resolved_sources))
            @client.on(events.MessageEdited(chats=resolved_sources))
            async def on_tg_deal(event):
                if event.chat_id and event.message:
                    raw_id, _ = utils.resolve_id(event.chat_id)
                    if target_raw_id and raw_id == target_raw_id:
                        return
                    LAST_MSG_IDS[raw_id] = max(LAST_MSG_IDS.get(raw_id, 0), event.message.id)
                chat = await event.get_chat()
                print(f"[TG EVENT] From {getattr(chat, 'title', event.chat_id)}", flush=True)
                await forward_deal(
                    client,
                    http_session,
                    ek_entity,
                    event.raw_text or "",
                    "TELEGRAM",
                    event.message,
                    event.chat_id,
                )

            asyncio.create_task(poll_channels(client, http_session, ek_entity, resolved_sources))

        wa_state = "ON" if (target_entity and MACRODROID_WEBHOOK_URL) else "OFF"
        print(
            f"Unified server live on port {port} | {me.first_name} -> @{EARNKARO_BOT} "
            f"| BVZ->WA: {wa_state} | Dedup: {DEDUP_TTL // 3600}h | Warmed keys: {len(SEEN_KEYS)}",
            flush=True,
        )
        await client.run_until_disconnected()
    finally:
        await http_session.close()
        if runner:
            await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
