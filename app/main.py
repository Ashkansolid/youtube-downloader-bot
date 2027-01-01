"""Application entrypoint: wires routers, Mini App server, and polling."""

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
from app.db import init_db
from app.utils import get_http_client, close_http_client
from app.services.gate import set_owner_menu
from app.handlers.common import router as common_router
from app.handlers.media import router as media_router
from app.web.server import build_app

async def main():
    await init_db()
    skw = {}
    if BOT_API_URL:
        skw["api"] = TelegramAPIServer.from_base(BOT_API_URL, is_local=True)
    session = AiohttpSession(**skw) if skw else None
    bot = Bot(BOT_TOKEN, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(common_router)
    dp.include_router(media_router)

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
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await close_http_client()
        await runner.cleanup()

def run() -> None:
    asyncio.run(main())
