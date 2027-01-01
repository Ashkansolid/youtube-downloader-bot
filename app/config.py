"""Application configuration, constants, and shared concurrency primitives."""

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

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")
BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ.get("OWNER_ID", "227032444"))
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").rstrip("/")
PORT = int(os.environ.get("PORT", "8080"))
BOT_API_URL = os.environ.get("BOT_API_URL", "").rstrip("/")
BGUTIL_URL = os.environ.get("BGUTIL_URL", "").rstrip("/")
GFW_API_BASE = os.environ.get("GFW_API_BASE", "").rstrip("/")
GFW_YT_KEY = os.environ.get("GFW_YT_KEY", "")
MAX_CONCURRENT = max(1, int(os.environ.get("MAX_CONCURRENT", "15")))
CACHE_ENABLED = os.environ.get("CACHE_ENABLED", "1").lower() not in ("0", "false", "no")
REACTION_EMOJI = os.environ.get("REACTION_EMOJI", "⚡")
REACTION_CUSTOM_EMOJI_ID = os.environ.get("REACTION_CUSTOM_EMOJI_ID") or None
BASE = Path(__file__).resolve().parent.parent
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
