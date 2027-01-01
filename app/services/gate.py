"""Forced-join channel gate, sponsor ads, keyboards, and owner menu."""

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

def welcome_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📖 راهنما", callback_data="help", style="primary"),
    ]])

def help_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔙 بازگشت", callback_data="back_home", style="primary"),
    ]])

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
