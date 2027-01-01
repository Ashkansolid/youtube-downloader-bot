"""Platform-specific media, link, callback, and channel handlers."""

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
from app.services.gate import *
from app.services.media import *

router = Router()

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
        InlineKeyboardButton(text="🎬 دانلود ویدیو", callback_data="dl:v:480", style="primary"),
        InlineKeyboardButton(text="🎵 دانلود MP3", callback_data="dl:a:128", style="success"),
    ]])
    await m.reply(f"{E_SPARK} چه فرمتی می‌خواهید؟", reply_markup=kb)

@router.channel_post(F.text | F.caption)
async def on_channel_link(m: Message, bot: Bot):
    txt = m.text or m.caption or ""
    match = YOUTUBE_RE.search(txt)
    if not match:
        return
    url = match.group(0)
    is_cached = bool(await cache_get(make_cache_key(url, "v", "480")))
    status = await m.reply(f"{E_UL} در حال ارسال..." if is_cached else f"{E_LOAD} در حال دانلود...")
    await process(bot, status, m.chat.id, url, "v", "480", reply_to_message_id=m.message_id)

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
