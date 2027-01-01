"""Owner/admin Mini App HTTP server and REST API."""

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
from app.services.gate import set_owner_menu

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
