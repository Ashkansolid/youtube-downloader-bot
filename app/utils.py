"""Shared utilities: Jalali dates, HTTP client lifecycle, alerts, and video probing."""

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

HTTP_CLIENT: aiohttp.ClientSession | None = None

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

def to_jalali_str(ts: int) -> str:
    d = datetime.fromtimestamp(ts, TZ).replace(tzinfo=None)
    return jdatetime.datetime.fromgregorian(datetime=d).strftime("%Y/%m/%d  %H:%M")

def jalali_to_ts(y, m, d, hh, mm) -> int:
    g = jdatetime.datetime(y, m, d, hh, mm).togregorian()
    return int(g.replace(tzinfo=TZ).timestamp())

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

async def close_http_client() -> None:
    global HTTP_CLIENT
    if HTTP_CLIENT and not HTTP_CLIENT.closed:
        await HTTP_CLIENT.close()
        HTTP_CLIENT = None
