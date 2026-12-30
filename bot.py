"""
Telegram YouTube downloader bot + owner-only Mini App panel.
Run:  python bot.py
"""
import asyncio
import hashlib
import hmac
import html as html_lib
import json
import logging
import os
import random
import re
import shutil
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

import aiohttp
import aiosqlite
import jdatetime
import psutil
import yt_dlp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, MenuButtonDefault,
                           MenuButtonWebApp, Message, ReactionTypeCustomEmoji,
                           ReactionTypeEmoji, URLInputFile, WebAppInfo)
from aiohttp import web
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")

# ───────────────────────── config ─────────────────────────
BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ.get("OWNER_ID", "227032444"))
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").rstrip("/")
PORT = int(os.environ.get("PORT", "8080"))
BOT_API_URL = os.environ.get("BOT_API_URL", "").rstrip("/")
BGUTIL_URL = os.environ.get("BGUTIL_URL", "").rstrip("/")
GFW_API_BASE = os.environ.get("GFW_API_BASE", "").rstrip("/")
GFW_YT_KEY = os.environ.get("GFW_YT_KEY", "")
MAX_CONCURRENT = max(1, int(os.environ.get("MAX_CONCURRENT", "15")))
HTTP_CLIENT: aiohttp.ClientSession | None = None
CACHE_ENABLED = os.environ.get("CACHE_ENABLED", "1").lower() not in ("0", "false", "no")
REACTION_EMOJI = os.environ.get("REACTION_EMOJI", "⚡")
REACTION_CUSTOM_EMOJI_ID = os.environ.get("REACTION_CUSTOM_EMOJI_ID") or None

BASE = Path(__file__).parent
DATA = Path(os.environ.get("DATA_DIR", BASE / "data"))
(DATA / "ads").mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / "bot.db"

TZ = ZoneInfo("Asia/Tehran")
IS_LOCAL_API = bool(BOT_API_URL)
MAX_BYTES = (2000 if IS_LOCAL_API else 50) * 1024 * 1024
MAX_CONVERT_IN = (2000 if IS_LOCAL_API else 20) * 1024 * 1024
MAX_SEND_STR = "۲ گیگابایت" if IS_LOCAL_API else "۵۰ مگابایت"
MAX_IN_STR = "۲ گیگابایت" if IS_LOCAL_API else "۲۰ مگابایت"
YOUTUBE_RE = re.compile(
    r"https?://(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/\S+", re.I
)
ANY_URL_RE = YOUTUBE_RE
MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
          "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]

START_TIME = time.time()
PROC = psutil.Process()
psutil.cpu_percent(None)  # prime
SEM = asyncio.Semaphore(MAX_CONCURRENT)  # حداکثر دانلود هم‌زمان
BUSY: set[int] = set()
_LAST_ALERT: dict[str, float] = {}
ALERT_COOLDOWN = 1800  # حداکثر یک هشدار در هر ۳۰ دقیقه برای هر نوع خطا

def pe(emoji_id: str, fallback: str) -> str:
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'


E_WAVE = pe("5219773947825889028", "👋")
E_SPARK = pe("5350444080084033572", "✨")
E_DL = pe("4965313018326942268", "⬇️")
E_UL = pe("4967897119760319376", "📤")
E_MUSIC = pe("4970133401857163956", "🎵")
E_HEAD = pe("4970075771985986281", "🎧")
E_DISC = pe("5309924890462134382", "📀")
E_LOAD = pe("5325543345760509967", "⏳")
E_WARN = pe("5215557810359639942", "⚠️")
E_ANN = pe("4967957395331351254", "📢")

WELCOME = (
    f"سلام {E_WAVE}\n"
    f"{E_DL} لینک ویدیوی <b>یوتیوب (YouTube)</b> را بفرستید تا به صورت <b>ویدیو</b> یا <b>MP3</b> دانلود کنم."
)

HELP_TEXT = (
    f"{E_SPARK} <b>راهنمای استفاده از ربات</b>\n\n"
    f"{E_DL} <b>دانلود از یوتیوب (YouTube):</b>\n"
    "لینک ویدیو یا شورتس یوتیوب را بفرستید و یکی از گزینه‌های <b>🎬 دانلود ویدیو</b> یا <b>🎵 دانلود MP3</b> را انتخاب کنید.\n\n"
    f"{E_WARN} <i>سقف ارسال فایل در این ربات {MAX_SEND_STR} است.</i>"
)

def welcome_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📖 راهنما", callback_data="help", style="primary"),
    ]])


def help_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔙 بازگشت", callback_data="back_home", style="primary"),
    ]])

# ───────────────────────── database ─────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, username TEXT, joined_at INTEGER);
CREATE TABLE IF NOT EXISTS channels(chat_id INTEGER PRIMARY KEY, title TEXT, link TEXT);
CREATE TABLE IF NOT EXISTS ads(id INTEGER PRIMARY KEY AUTOINCREMENT, photo TEXT, caption TEXT,
                               start_ts INTEGER, end_ts INTEGER, hours REAL);
CREATE TABLE IF NOT EXISTS stats(key TEXT PRIMARY KEY, value INTEGER);
CREATE TABLE IF NOT EXISTS media_cache(
    cache_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    file_id TEXT NOT NULL,
    title TEXT,
    performer TEXT,
    caption TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ig_links(
    short_id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS admins(
    user_id INTEGER PRIMARY KEY,
    added_at INTEGER NOT NULL
);
"""


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("PRAGMA synchronous=NORMAL;")
        await db.execute("PRAGMA busy_timeout=5000;")
        await db.executescript(SCHEMA)
        try:
            await db.execute("ALTER TABLE media_cache ADD COLUMN caption TEXT")
        except Exception:
            pass
        await db.commit()


async def db_exec(sql, args=()):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout=5000;")
        cur = await db.execute(sql, args)
        await db.commit()
        return cur.lastrowid


async def db_all(sql, args=()):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout=5000;")
        db.row_factory = aiosqlite.Row
        cur = await db.execute(sql, args)
        return [dict(r) for r in await cur.fetchall()]


def normalize_url(url: str) -> str:
    try:
        u = urllib.parse.urlsplit(url.strip())
        drop = {"si", "igsh", "igshid", "feature", "utm_source", "utm_medium", "utm_campaign"}
        q = [(k, v) for k, v in urllib.parse.parse_qsl(u.query) if k.lower() not in drop]
        return urllib.parse.urlunsplit((u.scheme.lower(), u.netloc.lower(), u.path.rstrip("/"), urllib.parse.urlencode(sorted(q)), ""))
    except Exception:
        return url.strip()


def make_cache_key(url: str, mode: str, quality: str) -> str:
    raw = f"{normalize_url(url)}|{mode}|{quality}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def cache_get(key: str):
    if not CACHE_ENABLED:
        return None
    rows = await db_all("SELECT kind, file_id, title, performer, caption FROM media_cache WHERE cache_key=?", (key,))
    return rows[0] if rows else None


async def cache_set(key: str, kind: str, file_id: str, title: str | None = None,
                    performer: str | None = None, caption: str | None = None):
    if not CACHE_ENABLED or not file_id:
        return
    await db_exec(
        "INSERT OR REPLACE INTO media_cache(cache_key,kind,file_id,title,performer,caption,created_at) VALUES(?,?,?,?,?,?,?)",
        (key, kind, file_id, title, performer, caption, int(time.time())),
    )


async def ig_link_save(url: str) -> str:
    sid = hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()[:16]
    await db_exec(
        "INSERT OR REPLACE INTO ig_links(short_id,url,created_at) VALUES(?,?,?)",
        (sid, url, int(time.time())),
    )
    return sid


async def ig_link_get(sid: str) -> str | None:
    rows = await db_all("SELECT url FROM ig_links WHERE short_id=?", (sid,))
    return rows[0]["url"] if rows else None


def is_bot_block_error(msg: str) -> bool:
    low = msg.lower()
    needles = (
        "sign in to confirm",
        "not a bot",
        "login required",
        "checkpoint_required",
        "http error 429",
        "too many requests",
    )
    return any(n in low for n in needles)


async def notify_owner_alert(bot: Bot, kind: str, detail: str):
    now = time.time()
    if now - _LAST_ALERT.get(kind, 0) < ALERT_COOLDOWN:
        return
    _LAST_ALERT[kind] = now
    short = html_lib.escape(detail[:300])
    try:
        await bot.send_message(
            OWNER_ID,
            f"{E_WARN} <b>هشدار سیستمی ({kind})</b>\n"
            f"<code>{short}</code>",
        )
    except Exception as e:
        log.warning("owner alert failed: %s", e)


async def bump(key):
    await db_exec(
        "INSERT INTO stats(key,value) VALUES(?,1) ON CONFLICT(key) DO UPDATE SET value=value+1", (key,)
    )


async def get_stat(key):
    r = await db_all("SELECT value FROM stats WHERE key=?", (key,))
    return r[0]["value"] if r else 0


async def is_admin(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    rows = await db_all("SELECT 1 FROM admins WHERE user_id=?", (user_id,))
    return bool(rows)


async def touch_user(u):
    await db_exec(
        "INSERT OR IGNORE INTO users(id,name,username,joined_at) VALUES(?,?,?,?)",
        (u.id, u.full_name, u.username, int(time.time())),
    )


# ───────────────────────── jalali helpers ─────────────────────────
def to_jalali_str(ts: int) -> str:
    d = datetime.fromtimestamp(ts, TZ).replace(tzinfo=None)
    return jdatetime.datetime.fromgregorian(datetime=d).strftime("%Y/%m/%d  %H:%M")


def jalali_to_ts(y, m, d, hh, mm) -> int:
    g = jdatetime.datetime(y, m, d, hh, mm).togregorian()
    return int(g.replace(tzinfo=TZ).timestamp())


# ───────────────────────── forced join ─────────────────────────
async def not_joined(bot: Bot, user_id: int):
    if await is_admin(user_id):
        return []
    missing = []
    for ch in await db_all("SELECT * FROM channels"):
        try:
            m = await bot.get_chat_member(ch["chat_id"], user_id)
            if m.status in ("left", "kicked") or (m.status == "restricted" and not m.is_member):
                missing.append(ch)
        except Exception as e:  # اگر ربات نتواند چک کند، کاربر را بلاک نمی‌کنیم
            log.warning("join check failed for %s: %s", ch["chat_id"], e)
    return missing


def join_kb(missing):
    rows = [[InlineKeyboardButton(text=f"📢 {c['title']}", url=c["link"], style="primary")] for c in missing]
    rows.append([InlineKeyboardButton(text="✅ عضو شدم", callback_data="chk", style="success")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def gate(bot: Bot, user_id: int, message: Message) -> bool:
    missing = await not_joined(bot, user_id)
    if missing:
        await message.answer(
            f"{E_ANN} برای استفاده از ربات، ابتدا در کانال‌های زیر عضو شوید و سپس روی «عضو شدم» بزنید:",
            reply_markup=join_kb(missing),
        )
        return False
    return True


# ───────────────────────── ads ─────────────────────────
async def send_ad(bot: Bot, chat_id: int):
    now = int(time.time())
    ads = await db_all("SELECT * FROM ads WHERE start_ts<=? AND end_ts>?", (now, now))
    if not ads:
        return
    ad = random.choice(ads)
    try:
        await bot.send_photo(chat_id, FSInputFile(ad["photo"]), caption=ad["caption"], parse_mode=None)
    except Exception as e:
        log.warning("ad send failed: %s", e)


# ───────────────────────── downloader ─────────────────────────
def spotify_meta(url: str) -> tuple[str, str, str | None]:
    """Fetch (title, artist, cover_url) from a public Spotify track page."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        page = resp.read().decode("utf-8", "ignore")
    tags = dict(re.findall(r'<meta\s+property="og:(title|description|image)"\s+content="([^"]+)"', page))
    title = html_lib.unescape(tags.get("title", "")).strip()
    desc = html_lib.unescape(tags.get("description", "")).strip()
    artist = desc.split("·")[0].strip() if "·" in desc else ""
    cover = tags.get("image") or None
    if not title:
        oe_url = "https://open.spotify.com/oembed?url=" + urllib.parse.quote(url, safe="")
        with urllib.request.urlopen(urllib.request.Request(oe_url, headers={"User-Agent": "Mozilla/5.0"}), timeout=10) as r:
            oe = json.loads(r.read().decode("utf-8", "ignore"))
        title = oe.get("title", "").strip()
        cover = cover or oe.get("thumbnail_url")
    if not title:
        raise ValueError("Spotify track metadata not found")
    return title, artist, cover


async def get_http_client() -> aiohttp.ClientSession:
    global HTTP_CLIENT
    if HTTP_CLIENT is None or HTTP_CLIENT.closed:
        connector = aiohttp.TCPConnector(limit=64, ttl_dns_cache=300, keepalive_timeout=60)
        timeout = aiohttp.ClientTimeout(total=120, connect=15)
        HTTP_CLIENT = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers={"User-Agent": "JetDL/1.0"},
        )
    return HTTP_CLIENT


async def gfw_get_json(path: str, params: dict) -> dict:
    client = await get_http_client()
    url = f"{GFW_API_BASE}{path}"
    async with client.get(url, params=params, timeout=aiohttp.ClientTimeout(total=45)) as resp:
        resp.raise_for_status()
        return await resp.json(content_type=None)


async def gfw_fetch_file(url: str, dest: Path) -> Path:
    client = await get_http_client()
    async with client.get(url, headers={"User-Agent": "Mozilla/5.0"}) as resp:
        resp.raise_for_status()
        with open(dest, "wb") as out:
            async for chunk in resp.content.iter_chunked(256 * 1024):
                out.write(chunk)
    return dest


def gfw_pick_media(items: list[dict], target_h: int) -> dict | None:
    if not items:
        return None
    def parse_h(it):
        q = str(it.get("quality") or "")
        m = re.search(r"(\d+)", q)
        return int(m.group(1)) if m else 0
    mp4s = [it for it in items if str(it.get("format", "")).lower() in ("mp4", "") and it.get("url")]
    pool = mp4s or [it for it in items if it.get("url")]
    if not pool:
        return None
    under = [it for it in pool if 0 < parse_h(it) <= target_h]
    if under:
        return max(under, key=parse_h)
    return max(pool, key=parse_h)


async def gfw_fetch_meta(url: str, mode: str = "v", quality: str = "720") -> dict | None:
    """Fetch YouTube video/audio via NestApi (proxied open.nestapi.ir links)."""
    from nestapi import NestApi

    def _call():
        with NestApi(timeout=45.0) as api:
            return api.call("youtube-downloader", {"url": url}).data

    d = await asyncio.get_running_loop().run_in_executor(None, _call)
    if not isinstance(d, dict):
        raise RuntimeError(f"NestApi invalid response: {d}")

    title = (d.get("title") or "YouTube").strip()
    cover = d.get("thumbnail") or None
    rec = d.get("recommended") if isinstance(d.get("recommended"), dict) else None
    videos = d.get("videos") if isinstance(d.get("videos"), list) else []
    audios = d.get("audios") if isinstance(d.get("audios"), list) else []
    medias = d.get("medias") if isinstance(d.get("medias"), list) else []

    def _parse_size(val) -> int | None:
        if val is None:
            return None
        if isinstance(val, (int, float)):
            return int(val)
        m = re.search(r"([\d.]+)\s*(B|KB|MB|GB)", str(val), re.I)
        if not m:
            return None
        num, unit = float(m.group(1)), m.group(2).upper()
        mult = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3}[unit]
        return int(num * mult)

    if mode == "a":
        aud_pick = next((x for x in audios if isinstance(x, dict) and x.get("url")), None)
        if aud_pick:
            return {
                "kind": "audio",
                "url": aud_pick["url"],
                "title": title,
                "artist": None,
                "cover": cover,
                "duration": None,
                "file_size": _parse_size(aud_pick.get("size")),
            }
        dl_url = (rec or {}).get("url") or next((x.get("url") for x in (videos + medias) if isinstance(x, dict) and x.get("url")), None)
        if not dl_url:
            raise RuntimeError("No downloadable URL in NestApi response")
        return {
            "kind": "audio",
            "url": dl_url,
            "title": title,
            "artist": None,
            "cover": cover,
            "duration": None,
            "file_size": None,
            "need_ffmpeg_mp3": True,
        }

    pick = rec if (rec and rec.get("url")) else None
    if not pick:
        va = [x for x in videos if isinstance(x, dict) and x.get("url") and x.get("kind") == "video+audio"]
        under = [x for x in va if (_parse_size(x.get("size")) or 0) <= MAX_BYTES]
        pick = (under or va or [None])[0]
    if not pick:
        cand = [x for x in (videos + medias) if isinstance(x, dict) and x.get("url")]
        under = [x for x in cand if (_parse_size(x.get("size")) or 0) <= MAX_BYTES]
        pick = (under or cand or [None])[0]
    if not pick:
        raise RuntimeError("No downloadable URL in NestApi response")
    return {
        "kind": "video",
        "url": pick["url"],
        "audio_url": None,
        "title": title,
        "artist": None,
        "cover": cover,
        "duration": None,
        "file_size": _parse_size(pick.get("size")),
    }

def probe_video(path: Path) -> tuple[int | None, int | None, int | None]:
    """Return (duration_sec, width, height) using ffprobe."""
    try:
        import subprocess
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=10,
        )
        data = json.loads(out.stdout or "{}")
        streams = data.get("streams") or []
        w = int(streams[0]["width"]) if streams and streams[0].get("width") else None
        h = int(streams[0]["height"]) if streams and streams[0].get("height") else None
        dur_raw = (data.get("format") or {}).get("duration")
        dur = int(round(float(dur_raw))) if dur_raw else None
        return dur, w, h
    except Exception:
        return None, None, None


def download(url: str, out_dir: str, mode: str, quality: str):
    opts = {
        "outtmpl": f"{out_dir}/%(id)s.%(ext)s",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 30,
        "retries": 3,
        "max_filesize": MAX_BYTES,
        "match_filter": yt_dlp.utils.match_filter_func("duration <=? 3600"),
    }
    if BGUTIL_URL:
        opts["extractor_args"] = {"youtubepot-bgutilhttp": {"base_url": [BGUTIL_URL]}}

    artist = None
    thumb_path = None
    sp_title = None
    targets = [url]

    if mode == "s":
        sp_title, artist, cover_url = spotify_meta(url)
        q_yt = f"{artist} - {sp_title} audio" if artist else f"{sp_title} audio"
        q_sc = f"{artist} - {sp_title}" if artist else sp_title
        targets = [f"ytsearch1:{q_yt}", f"scsearch1:{q_sc}"]
        if cover_url:
            try:
                tp = Path(out_dir) / "cover.jpg"
                with urllib.request.urlopen(urllib.request.Request(cover_url, headers={"User-Agent": "Mozilla/5.0"}), timeout=10) as r:
                    tp.write_bytes(r.read())
                thumb_path = tp
            except Exception:
                pass

    if mode in ("a", "s"):
        bitrate = quality if quality in ("128", "320") else "128"
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": bitrate}
        ]
    else:
        h = int(quality) if quality in ("1080", "720", "480", "360") else 720
        if IS_LOCAL_API:
            opts["format"] = (
                f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/"
                f"b[height<={h}][ext=mp4]/"
                f"bv*[height<={h}]+ba/"
                f"b[height<={h}]/b[ext=mp4]/b"
            )
        else:
            opts["format"] = (
                f"bv*[height<={h}][ext=mp4][filesize<46M]+ba[ext=m4a]/"
                f"b[height<={h}][ext=mp4][filesize<49M]/"
                f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/"
                f"b[height<={h}][ext=mp4]/"
                f"bv*[height<={h}]+ba/"
                f"b[height<={h}]/b[ext=mp4]/b"
            )
        opts["merge_output_format"] = "mp4"

    last_err = None
    info = None
    for t in targets:
        try:
            with yt_dlp.YoutubeDL(dict(opts)) as ydl:
                info = ydl.extract_info(t, download=True)
            last_err = None
            break
        except Exception as e:
            last_err = e
            log.warning("yt-dlp attempt failed (target=%s): %s", t[:24], e)
    if last_err is not None:
        raise last_err
    files = [p for p in Path(out_dir).iterdir() if p.is_file() and p != thumb_path]
    if not files:
        raise FileNotFoundError("no output (too long / too big)")
    title = sp_title or (info or {}).get("title") or "Audio"
    return max(files, key=lambda p: p.stat().st_size), title, artist, thumb_path


async def process(bot: Bot, status: Message, chat_id: int, url: str, mode: str, quality: str,
                  reply_to_message_id: int | None = None, is_ig: bool = False):
    ckey = make_cache_key(url, mode, quality)
    ig_kb = None
    if is_ig and mode == "v":
        sid = await ig_link_save(url)
        ig_kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🎵 نسخه MP3", callback_data=f"igmp3:{sid}", style="success"),
        ]])

    cached = await cache_get(ckey)
    if cached:
        try:
            if cached["kind"] == "audio":
                await bot.send_audio(
                    chat_id, cached["file_id"],
                    title=(cached["title"] or "Audio")[:64],
                    performer=cached["performer"][:64] if cached.get("performer") else None,
                    reply_to_message_id=reply_to_message_id,
                )
            else:
                cap = (cached.get("caption") or "")[:1000] or None
                await bot.send_video(
                    chat_id, cached["file_id"],
                    caption=cap,
                    parse_mode=None,
                    supports_streaming=True,
                    reply_markup=ig_kb,
                    reply_to_message_id=reply_to_message_id,
                )
            await status.delete()
            await bump("downloads")
            await bump("cache_hits")
            await send_ad(bot, chat_id)
            return
        except Exception as e:
            log.warning("cache send failed, redownloading: %s", e)

    tmp = tempfile.mkdtemp(prefix="dl_")
    try:
        async with SEM:
            meta = None
            if GFW_YT_KEY:
                try:
                    meta = await gfw_fetch_meta(url, mode, quality)
                except Exception as e:
                    log.warning("GFw API failed, falling back to yt-dlp: %s", e)

            if meta:
                if meta.get("file_size") and meta["file_size"] > MAX_BYTES:
                    await status.edit_text(
                        f"❌ حجم فایل بیشتر از {MAX_SEND_STR} است."
                    )
                    return
                await status.edit_text(f"{E_UL} در حال ارسال...")
                safe_name = re.sub(r'[\x00-\x1f\\/:*?"<>|\r\n]+', "_", meta["title"]).strip(" ._")[:48] or "media"
                if not meta.get("need_ffmpeg_mp3") and not meta.get("audio_url"):
                    try:
                        if meta["kind"] == "audio":
                            sent = await bot.send_audio(
                                chat_id,
                                URLInputFile(meta["url"], filename=f"{safe_name}.mp3"),
                                title=meta["title"][:64],
                                performer=meta["artist"][:64] if meta["artist"] else None,
                                duration=meta["duration"],
                                thumbnail=URLInputFile(meta["cover"], filename="cover.jpg") if meta.get("cover") else None,
                                reply_to_message_id=reply_to_message_id,
                            )
                            if sent.audio:
                                await cache_set(ckey, "audio", sent.audio.file_id, meta["title"][:64], meta["artist"][:64] if meta["artist"] else None)
                        else:
                            cap = (meta.get("caption") or "")[:1000] or None
                            sent = await bot.send_video(
                                chat_id,
                                URLInputFile(meta["url"], filename=f"{safe_name}.mp4"),
                                caption=cap,
                                parse_mode=None,
                                duration=meta["duration"],
                                supports_streaming=True,
                                reply_markup=ig_kb,
                                reply_to_message_id=reply_to_message_id,
                            )
                            if sent.video:
                                await cache_set(ckey, "video", sent.video.file_id, meta["title"][:64], caption=cap)
                        await status.delete()
                        await bump("downloads")
                        await send_ad(bot, chat_id)
                        return
                    except Exception as e:
                        log.warning("URLInputFile failed, falling back to local fetch: %s", e)

                ext = "mp3" if meta["kind"] == "audio" and not meta.get("need_ffmpeg_mp3") else "mp4"
                path = await gfw_fetch_file(meta["url"], Path(tmp) / f"{safe_name}.{ext}")
                if meta.get("need_ffmpeg_mp3"):
                    mp3_path = Path(tmp) / f"{safe_name}.mp3"
                    proc = await asyncio.create_subprocess_exec(
                        "ffmpeg", "-y", "-i", str(path), "-vn", "-codec:a", "libmp3lame", "-b:a", "128k", str(mp3_path),
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    )
                    await proc.wait()
                    path = mp3_path
                elif meta.get("audio_url"):
                    dur_p, _, _ = await asyncio.get_running_loop().run_in_executor(None, probe_video, path)
                    import subprocess
                    pr = subprocess.run(
                        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
                        capture_output=True, text=True,
                    )
                    if not pr.stdout.strip():
                        aud_path = await gfw_fetch_file(meta["audio_url"], Path(tmp) / "aud.m4a")
                        merged = Path(tmp) / f"{safe_name}_merged.mp4"
                        proc = await asyncio.create_subprocess_exec(
                            "ffmpeg", "-y", "-i", str(path), "-i", str(aud_path),
                            "-c:v", "copy", "-c:a", "aac", "-shortest", str(merged),
                            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                        )
                        await proc.wait()
                        path = merged
                thumb = None
                if meta.get("cover"):
                    try:
                        thumb = await gfw_fetch_file(meta["cover"], Path(tmp) / "cover.jpg")
                    except Exception:
                        thumb = None
                title, artist, caption = meta["title"], meta["artist"], meta.get("caption")
            else:
                dl_res = await asyncio.get_running_loop().run_in_executor(
                    None, download, url, tmp, mode, quality
                )
                if len(dl_res) == 5:
                    path, title, artist, thumb, caption = dl_res
                else:
                    path, title, artist, thumb = dl_res
                    caption = None
        if path.stat().st_size > MAX_BYTES:
            if mode == "v":
                await status.edit_text(
                    f"❌ حجم ویدیو در کیفیت <b>{quality}p</b> بیشتر از {MAX_SEND_STR} است.\n"
                    "💡 لطفاً کیفیت پایین‌تر یا نسخه <b>MP3</b> را انتخاب کنید."
                )
            else:
                await status.edit_text(
                    f"❌ حجم فایل MP3 بیشتر از {MAX_SEND_STR} است. کیفیت <b>128k</b> را امتحان کنید."
                )
            return
        await status.edit_text(f"{E_UL} در حال ارسال...")
        f = FSInputFile(path)
        if mode in ("a", "s", "c"):
            sent = await bot.send_audio(
                chat_id, f,
                title=title[:64],
                performer=artist[:64] if artist else None,
                thumbnail=FSInputFile(thumb) if thumb and thumb.exists() else None,
                reply_to_message_id=reply_to_message_id,
            )
            if sent.audio:
                await cache_set(ckey, "audio", sent.audio.file_id, title[:64], artist[:64] if artist else None)
        else:
            cap = (caption or "")[:1000] or None
            dur, vw, vh = await asyncio.get_running_loop().run_in_executor(None, probe_video, path)
            sent = await bot.send_video(
                chat_id, f,
                caption=cap,
                parse_mode=None,
                duration=dur,
                width=vw,
                height=vh,
                supports_streaming=True,
                reply_markup=ig_kb,
                reply_to_message_id=reply_to_message_id,
            )
            if sent.video:
                await cache_set(ckey, "video", sent.video.file_id, title[:64], caption=cap)
        await status.delete()
        await bump("downloads")
        await send_ad(bot, chat_id)
    except Exception as e:
        log.exception("download failed")
        if is_bot_block_error(str(e)):
            await notify_owner_alert(bot, "bot_block", str(e))
        try:
            await status.edit_text(
                f"{E_WARN} <b>دانلود ناموفق بود!</b>\n"
                "لینک خصوصی/نامعتبر است."
            )
        except Exception:
            pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ───────────────────────── bot handlers ─────────────────────────
router = Router()


async def set_owner_menu(bot: Bot, chat_id: int = OWNER_ID):
    if not WEBAPP_URL:
        return
    try:
        await bot.set_chat_menu_button(
            chat_id=chat_id,
            menu_button=MenuButtonWebApp(text="⚙️ پنل", web_app=WebAppInfo(url=WEBAPP_URL)),
        )
    except Exception as e:
        log.warning("set menu button failed: %s", e)


@router.message(CommandStart())
async def on_start(m: Message, bot: Bot):
    await touch_user(m.from_user)
    if await is_admin(m.from_user.id):
        await set_owner_menu(bot, m.from_user.id)
    if not await gate(bot, m.from_user.id, m):
        return
    await m.answer(WELCOME, reply_markup=welcome_kb())


@router.callback_query(F.data == "help")
async def on_help(cb: CallbackQuery):
    await cb.answer()
    await cb.message.edit_text(HELP_TEXT, reply_markup=help_kb())


@router.callback_query(F.data == "back_home")
async def on_back_home(cb: CallbackQuery):
    await cb.answer()
    await cb.message.edit_text(WELCOME, reply_markup=welcome_kb())


@router.callback_query(F.data == "chk")
async def on_check(cb: CallbackQuery, bot: Bot):
    if await not_joined(bot, cb.from_user.id):
        await cb.answer("هنوز در همه کانال‌ها عضو نشده‌اید ❗", show_alert=True)
        return
    await cb.answer("✅ عضویت تایید شد")
    await cb.message.edit_text(WELCOME, reply_markup=welcome_kb())


async def react_to_link(m: Message):
    try:
        if REACTION_CUSTOM_EMOJI_ID:
            await m.react([ReactionTypeCustomEmoji(custom_emoji_id=REACTION_CUSTOM_EMOJI_ID)])
        else:
            await m.react([ReactionTypeEmoji(emoji=REACTION_EMOJI)])
    except Exception as e:
        log.debug("react failed: %s", e)


@router.message(F.text & ~F.text.startswith("/"))
async def on_link(m: Message, bot: Bot):
    if not YOUTUBE_RE.search(m.text):
        if m.chat.type == "private":
            await touch_user(m.from_user)
            await m.reply("لطفاً لینک معتبر ویدیوی یوتیوب (YouTube) بفرستید.")
        return
    await touch_user(m.from_user)
    await react_to_link(m)
    if not await gate(bot, m.from_user.id, m):
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎬 دانلود ویدیو", callback_data="dl:v:720", style="primary"),
        InlineKeyboardButton(text="🎵 دانلود MP3", callback_data="dl:a:128", style="success"),
    ]])
    await m.reply(f"{E_SPARK} چه فرمتی می‌خواهید؟", reply_markup=kb)

@router.callback_query(F.data.startswith("dl:"))
async def on_choice(cb: CallbackQuery, bot: Bot):
    uid = cb.from_user.id
    if await not_joined(bot, uid):
        await cb.answer("ابتدا در کانال‌ها عضو شوید و /start بزنید.", show_alert=True)
        return
    parts = cb.data.split(":")
    if len(parts) != 3 or parts[1] not in ("v", "a", "s", "c") or parts[2] not in ("1080", "720", "480", "360", "128", "320"):
        await cb.answer("گزینه نامعتبر است.", show_alert=True)
        return
    mode, quality = parts[1], parts[2]
    src = cb.message.reply_to_message
    match = ANY_URL_RE.search(src.text or "") if src else None
    if not match:
        await cb.answer("لینک پیدا نشد؛ دوباره بفرستید.", show_alert=True)
        return
    if uid in BUSY:
        await cb.answer("یک درخواست در حال انجام دارید.", show_alert=True)
        return
    await cb.answer()
    BUSY.add(uid)
    try:
        url = match.group(0)
        is_cached = bool(await cache_get(make_cache_key(url, mode, quality)))
        if is_cached:
            await cb.message.edit_text(f"{E_UL} در حال ارسال...")
        else:
            label = f"ویدیو {quality}p" if mode == "v" else f"MP3 ({quality}k)"
            await cb.message.edit_text(f"{E_LOAD} در حال دانلود {label}...")
        await process(bot, cb.message, cb.message.chat.id, url, mode, quality)
    finally:
        BUSY.discard(uid)


@router.message(F.video | F.document.mime_type.startswith("video/"))
async def on_video(m: Message, bot: Bot):
    await touch_user(m.from_user)
    if not await gate(bot, m.from_user.id, m):
        return
    obj = m.video or m.document
    if obj.file_size and obj.file_size > MAX_CONVERT_IN:
        await m.reply(f"❌ حداکثر حجم فایل برای تبدیل {MAX_IN_STR} است.")
        return
    if m.from_user.id in BUSY:
        await m.reply("یک درخواست در حال انجام دارید.")
        return
    BUSY.add(m.from_user.id)
    status = await m.reply(f"{E_LOAD} در حال تبدیل به MP3...")
    tmp = tempfile.mkdtemp(prefix="cv_")
    try:
        src, out = Path(tmp) / "in.bin", Path(tmp) / "out.mp3"
        await bot.download(obj, destination=src)
        async with SEM:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-i", str(src), "-vn", "-codec:a", "libmp3lame", "-b:a", "128k", str(out),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
        if not out.exists() or out.stat().st_size == 0:
            raise RuntimeError("ffmpeg failed")
        await bot.send_audio(m.chat.id, FSInputFile(out), title="Audio")
        await status.delete()
        await bump("downloads")
        await send_ad(bot, m.chat.id)
    except Exception:
        log.exception("convert failed")
        await status.edit_text("❌ تبدیل انجام نشد.")
    finally:
        BUSY.discard(m.from_user.id)
        shutil.rmtree(tmp, ignore_errors=True)


# ───────────────────────── mini app API ─────────────────────────
def verify_init_data(init_data: str):
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        got = pairs.pop("hash", None)
        if not got:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, got):
            return None
        if time.time() - int(pairs.get("auth_date", 0)) > 86400:
            return None
        return json.loads(pairs["user"])
    except Exception:
        return None


@web.middleware
async def auth_mw(request: web.Request, handler):
    if request.path.startswith("/api/"):
        user = verify_init_data(request.headers.get("X-Init-Data", ""))
        if not user or not await is_admin(user.get("id")):
            return web.json_response({"error": "forbidden"}, status=403)
        request["uid"] = user["id"]
    return await handler(request)


def jerr(msg, status=400):
    return web.json_response({"error": msg}, status=status)


async def index(request):
    return web.FileResponse(BASE / "webapp" / "index.html", headers={"Cache-Control": "no-store"})


async def api_now(request):
    j = jdatetime.datetime.fromgregorian(datetime=datetime.now(TZ).replace(tzinfo=None))
    return web.json_response(
        {"y": j.year, "m": j.month, "d": j.day, "time": j.strftime("%H:%M"), "months": MONTHS}
    )


async def api_overview(request):
    vm = psutil.virtual_memory()
    disk = shutil.disk_usage(str(DATA))
    users = (await db_all("SELECT COUNT(*) c FROM users"))[0]["c"]
    return web.json_response({
        "ram": {"total": vm.total, "used": vm.total - vm.available, "percent": round(vm.percent, 1)},
        "cpu": psutil.cpu_percent(None),
        "proc_rss": PROC.memory_info().rss,
        "disk": {"total": disk.total, "used": disk.used, "percent": round(disk.used / disk.total * 100, 1)},
        "users": users,
        "downloads": await get_stat("downloads"),
        "uptime": int(time.time() - START_TIME),
    })


async def api_users(request):
    total = (await db_all("SELECT COUNT(*) c FROM users"))[0]["c"]
    rows = await db_all("SELECT id, name, username, joined_at FROM users ORDER BY joined_at DESC LIMIT 100")
    items = [
        {
            "id": r["id"],
            "name": r["name"] or "",
            "username": r["username"] or "",
            "joined": to_jalali_str(r["joined_at"]),
        }
        for r in rows
    ]
    return web.json_response({"total": total, "items": items})


async def api_ch_list(request):
    return web.json_response(await db_all("SELECT * FROM channels"))


async def api_ch_add(request):
    bot: Bot = request.app["bot"]
    b = await request.json()
    ident = (b.get("chat") or "").strip()
    custom_title = (b.get("title") or "").strip()
    link = (b.get("link") or "").strip()
    if not ident:
        return jerr("آیدی یا لینک کانال را وارد کنید.")
    m = re.match(r"^(?:https?://)?t\.me/([A-Za-z0-9_]{4,})/?$", ident)
    if m:
        ident = "@" + m.group(1)
    elif re.fullmatch(r"-?\d+", ident):
        ident = int(ident)
    elif not ident.startswith("@"):
        ident = "@" + ident
    if link and not link.startswith("https://t.me/"):
        return jerr("لینک دعوت باید با https://t.me/ شروع شود.")
    try:
        chat = await bot.get_chat(ident)
    except Exception:
        return jerr("کانال پیدا نشد. آیدی را بررسی کنید.")
    try:
        me = await bot.get_chat_member(chat.id, request.app["bot_id"])
    except Exception:
        return jerr("ربات به کانال دسترسی ندارد؛ آن را ادمین کنید.")
    if me.status not in ("administrator", "creator"):
        return jerr("ربات باید ادمین کانال باشد.")
    if not link and chat.username:
        link = f"https://t.me/{chat.username}"
    if not link:
        return jerr("کانال خصوصی است؛ لینک دعوت را هم وارد کنید.")
    title = custom_title or chat.title or str(chat.id)
    await db_exec(
        "INSERT OR REPLACE INTO channels(chat_id,title,link) VALUES(?,?,?)",
        (chat.id, title, link),
    )
    return web.json_response({"ok": True})


async def api_ch_del(request):
    await db_exec("DELETE FROM channels WHERE chat_id=?", (int(request.match_info["cid"]),))
    return web.json_response({"ok": True})


async def api_ads_list(request):
    now = int(time.time())
    out = []
    for r in await db_all("SELECT * FROM ads ORDER BY start_ts DESC"):
        status = "active" if r["start_ts"] <= now < r["end_ts"] else ("pending" if now < r["start_ts"] else "expired")
        out.append({
            "id": r["id"], "caption": r["caption"], "hours": r["hours"],
            "start": to_jalali_str(r["start_ts"]), "end": to_jalali_str(r["end_ts"]), "status": status,
        })
    return web.json_response(out)


async def api_ads_add(request):
    data = await request.post()
    photo = data.get("photo")
    caption = (data.get("caption") or "").strip()
    if not hasattr(photo, "file"):
        return jerr("عکس تبلیغ را انتخاب کنید.")
    if not caption:
        return jerr("کپشن را وارد کنید.")
    if len(caption) > 1000:
        return jerr("کپشن حداکثر ۱۰۰۰ کاراکتر باشد.")
    try:
        y, mo, d = int(data["y"]), int(data["m"]), int(data["d"])
        hh, mm = map(int, str(data["time"]).split(":"))
        hours = float(data["hours"])
        start_ts = jalali_to_ts(y, mo, d, hh, mm)
    except Exception:
        return jerr("تاریخ یا ساعت نامعتبر است.")
    if not 0 < hours <= 24 * 365:
        return jerr("مدت فعال‌بودن نامعتبر است.")
    ext = Path(photo.filename or "").suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png"):
        return jerr("فقط عکس JPG یا PNG مجاز است.")
    content = photo.file.read()
    if len(content) > 5 * 1024 * 1024:
        return jerr("حجم عکس حداکثر ۵ مگابایت باشد.")
    path = DATA / "ads" / f"{uuid.uuid4().hex}{ext}"
    path.write_bytes(content)
    await db_exec(
        "INSERT INTO ads(photo,caption,start_ts,end_ts,hours) VALUES(?,?,?,?,?)",
        (str(path), caption, start_ts, start_ts + int(hours * 3600), hours),
    )
    return web.json_response({"ok": True})


async def api_ads_del(request):
    aid = int(request.match_info["aid"])
    rows = await db_all("SELECT photo FROM ads WHERE id=?", (aid,))
    if rows:
        Path(rows[0]["photo"]).unlink(missing_ok=True)
    await db_exec("DELETE FROM ads WHERE id=?", (aid,))
    return web.json_response({"ok": True})


async def api_ads_photo(request):
    rows = await db_all("SELECT photo FROM ads WHERE id=?", (int(request.match_info["aid"]),))
    if not rows or not Path(rows[0]["photo"]).exists():
        return jerr("not found", 404)
    return web.FileResponse(rows[0]["photo"])


async def api_admins_list(request):
    rows = await db_all("SELECT user_id, added_at FROM admins ORDER BY added_at DESC")
    items = [{"user_id": OWNER_ID, "is_owner": True, "added": "مالک اصلی"}]
    for r in rows:
        if r["user_id"] != OWNER_ID:
            items.append({"user_id": r["user_id"], "is_owner": False, "added": to_jalali_str(r["added_at"])})
    return web.json_response(items)


async def api_admins_add(request):
    bot: Bot = request.app["bot"]
    b = await request.json()
    raw = str(b.get("user_id") or "").strip()
    if not re.fullmatch(r"\d+", raw):
        return jerr("آیدی عددی معتبر وارد کنید.")
    uid = int(raw)
    if uid == OWNER_ID:
        return jerr("مالک اصلی از قبل ادمین است.")
    await db_exec("INSERT OR REPLACE INTO admins(user_id, added_at) VALUES(?,?)", (uid, int(time.time())))
    await set_owner_menu(bot, uid)
    try:
        await bot.send_message(
            uid,
            "🛡️ <b>شما به عنوان ادمین ربات اضافه شدید!</b>\n"
            "اکنون می‌توانید از دکمه‌ی «⚙️ پنل» در منوی ربات به پنل مدیریت دسترسی داشته باشید.",
        )
    except Exception as e:
        log.warning("notify new admin failed: %s", e)
    return web.json_response({"ok": True})


async def api_admins_del(request):
    bot: Bot = request.app["bot"]
    uid = int(request.match_info["uid"])
    if uid == OWNER_ID:
        return jerr("امکان حذف مالک اصلی وجود ندارد.")
    await db_exec("DELETE FROM admins WHERE user_id=?", (uid,))
    try:
        await bot.set_chat_menu_button(chat_id=uid, menu_button=MenuButtonDefault())
    except Exception:
        pass
    return web.json_response({"ok": True})


async def run_broadcast(bot: Bot, admin_id: int, text: str, media_path: Path | None, media_kind: str | None):
    rows = await db_all("SELECT id FROM users")
    total = len(rows)
    sent = 0
    blocked = 0
    failed = 0
    try:
        for r in rows:
            uid = r["id"]
            try:
                if media_path and media_kind == "photo":
                    await bot.send_photo(uid, FSInputFile(media_path), caption=text or None, parse_mode=None)
                elif media_path and media_kind == "video":
                    await bot.send_video(uid, FSInputFile(media_path), caption=text or None, parse_mode=None, supports_streaming=True)
                else:
                    await bot.send_message(uid, text, parse_mode=None)
                sent += 1
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 0.5)
                try:
                    if media_path and media_kind == "photo":
                        await bot.send_photo(uid, FSInputFile(media_path), caption=text or None, parse_mode=None)
                    elif media_path and media_kind == "video":
                        await bot.send_video(uid, FSInputFile(media_path), caption=text or None, parse_mode=None, supports_streaming=True)
                    else:
                        await bot.send_message(uid, text, parse_mode=None)
                    sent += 1
                except Exception:
                    failed += 1
            except TelegramForbiddenError:
                blocked += 1
            except Exception as e:
                log.debug("broadcast send err (%s): %s", uid, e)
                failed += 1
            await asyncio.sleep(0.04)
    finally:
        if media_path:
            shutil.rmtree(media_path.parent, ignore_errors=True)

    report = (
        "📣 <b>گزارش پایان پیام همگانی</b>\n\n"
        f"👥 کل کاربران: <b>{total}</b>\n"
        f"✅ ارسال موفق: <b>{sent}</b>\n"
        f"🚫 بلاک کرده: <b>{blocked}</b>\n"
        f"⚠️ ناموفق دیگر: <b>{failed}</b>"
    )
    try:
        await bot.send_message(admin_id, report)
    except Exception:
        pass


async def api_broadcast(request):
    bot: Bot = request.app["bot"]
    reader = await request.multipart()
    caption = ""
    media_path = None
    media_kind = None
    tmp_dir = None

    while True:
        part = await reader.next()
        if part is None:
            break
        if part.name == "caption":
            caption = (await part.text()).strip()
        elif part.name == "media" and part.filename:
            ctype = (part.headers.get("Content-Type") or "").lower()
            ext = Path(part.filename).suffix.lower()
            if ctype.startswith("video/") or ext in (".mp4", ".mov", ".mkv", ".webm", ".avi"):
                media_kind = "video"
                ext = ext or ".mp4"
            else:
                media_kind = "photo"
                ext = ext or ".jpg"
            tmp_dir = Path(tempfile.mkdtemp(prefix="bc_"))
            media_path = tmp_dir / f"media{ext}"
            with open(media_path, "wb") as f:
                while True:
                    chunk = await part.read_chunk(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)

    if not caption and not media_path:
        return jerr("متن یا فایل (عکس/ویدیو) را وارد کنید.")
    if media_path and len(caption) > 1024:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return jerr("کپشن مدیا در تلگرام حداکثر ۱۰۲۴ کاراکتر می‌تواند باشد.")

    total = (await db_all("SELECT COUNT(*) c FROM users"))[0]["c"]
    asyncio.create_task(run_broadcast(bot, request["uid"], caption, media_path, media_kind))
    return web.json_response({"ok": True, "total": total})


def build_app(bot) -> web.Application:
    app = web.Application(middlewares=[auth_mw], client_max_size=0)
    app["bot"] = bot
    app["bot_id"] = 0
    r = app.router
    r.add_get("/", index)
    r.add_get("/api/now", api_now)
    r.add_get("/api/overview", api_overview)
    r.add_get("/api/users", api_users)
    r.add_get("/api/admins", api_admins_list)
    r.add_post("/api/admins", api_admins_add)
    r.add_delete("/api/admins/{uid}", api_admins_del)
    r.add_post("/api/broadcast", api_broadcast)
    r.add_get("/api/channels", api_ch_list)
    r.add_post("/api/channels", api_ch_add)
    r.add_delete("/api/channels/{cid}", api_ch_del)
    r.add_get("/api/ads", api_ads_list)
    r.add_post("/api/ads", api_ads_add)
    r.add_delete("/api/ads/{aid}", api_ads_del)
    r.add_get("/api/ads/{aid}/photo", api_ads_photo)
    return app


# ───────────────────────── main ─────────────────────────
async def main():
    await init_db()
    skw = {}
    if BOT_API_URL:
        skw["api"] = TelegramAPIServer.from_base(BOT_API_URL, is_local=True)
    session = AiohttpSession(**skw) if skw else None
    bot = Bot(BOT_TOKEN, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    app = build_app(bot)
    app["bot_id"] = (await bot.get_me()).id
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("Mini App server on :%s", PORT)

    await set_owner_menu(bot)
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await get_http_client()
        await dp.start_polling(bot)
    finally:
        if HTTP_CLIENT and not HTTP_CLIENT.closed:
            await HTTP_CLIENT.close()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
