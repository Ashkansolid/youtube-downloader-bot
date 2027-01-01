"""Media download, GFW API integration, yt-dlp/ffmpeg processing, and recognition."""

from __future__ import annotations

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
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonDefault,
    MenuButtonWebApp,
    Message,
    ReactionTypeCustomEmoji,
    ReactionTypeEmoji,
    URLInputFile,
    WebAppInfo,
)
from aiohttp import web
from dotenv import load_dotenv
from app.config import *
from app.db import *
from app.utils import *
from app.services.gate import send_ad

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

async def gfw_fetch_meta(url: str, mode: str = "v", quality: str = "480") -> dict | None:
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
