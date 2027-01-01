"""Common bot handlers: /start, help, forced-join check, and channel leave."""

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
from app.services.gate import *

router = Router()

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
