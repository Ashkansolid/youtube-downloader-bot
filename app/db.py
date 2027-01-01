"""SQLite database initialization, user/admin helpers, stats, and cache."""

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
from app.utils import normalize_url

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
