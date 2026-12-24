import asyncio
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse, unquote

import aiohttp
from dotenv import load_dotenv

load_dotenv()

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
TARGET_CHAT_ID_RAW = os.getenv("TARGET_CHAT_ID", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "0") or 0)
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "48"))
MAX_FILES = int(os.getenv("MAX_FILES", "50"))
MAX_DEPTH = int(os.getenv("MAX_DEPTH", "8"))
STATUS_INTERVAL = float(os.getenv("STATUS_INTERVAL", "2.5"))

API_BASE = "https://api.gofile.io"
USER_AGENT = os.getenv(
    "GOFILE_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
).strip()
GOFILE_LINK_RE = re.compile(r"https?://(?:www\.)?gofile\.io/d/[A-Za-z0-9_-]+(?:::[^\s]+)?", re.I)
WEBSITE_TOKEN_SALT_FALLBACK = os.getenv("GOFILE_WT_SALT", "12af056dacea0b").strip()


logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("gofile-bot")


class GoFileError(Exception):
    pass


def parse_target_chat():
    if not TARGET_CHAT_ID_RAW:
        return None
    try:
        return int(TARGET_CHAT_ID_RAW)
    except ValueError:
        return TARGET_CHAT_ID_RAW


TARGET_CHAT_ID = parse_target_chat()


def safe_filename(name: str) -> str:
    name = unquote(str(name or "gofile_download"))
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip(" .")
    return (name or "gofile_download")[:180]


def extract_code(text: str) -> str | None:
    match = GOFILE_LINK_RE.search(text or "")
    if not match:
        return None
    parsed = urlparse(match.group(0))
    if parsed.hostname not in {"gofile.io", "www.gofile.io"}:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2 or parts[0] != "d":
        return None
    return parts[1]


# Adapted from SilentDemonSD/WZML-X gofile() website-token flow.
_website_salt_cache = {"value": None, "expires": 0.0}


async def get_website_salt(session: aiohttp.ClientSession, time_slot: int) -> str:
    """Read GoFile's current website-token salt; use the repo's fallback if unavailable."""
    now = time.monotonic()
    if _website_salt_cache["value"] and now < _website_salt_cache["expires"]:
        return _website_salt_cache["value"]
    try:
        async with session.get(
            "https://gofile.io/js/wt.obf.js",
            headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        ) as response:
            if response.status == 200:
                js = await response.text()
                js = re.sub(r"\\\\x([0-9a-fA-F]{2})",
                            lambda m: chr(int(m.group(1), 16)), js)
                marker = js.find("generateWT")
                if marker >= 0:
                    match = re.search(r"'([0-9a-f]{14})'", js[marker:])
                    if match:
                        _website_salt_cache["value"] = match.group(1)
                        _website_salt_cache["expires"] = now + 1800
                        return match.group(1)
    except (aiohttp.ClientError, asyncio.TimeoutError):
        log.warning("Could not fetch GoFile website-token salt; using fallback salt.")
    _website_salt_cache["value"] = WEBSITE_TOKEN_SALT_FALLBACK
    _website_salt_cache["expires"] = now + 300
    return WEBSITE_TOKEN_SALT_FALLBACK


async def create_guest_token(session: aiohttp.ClientSession) -> str:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip, deflate, br",
        "Accept": "*/*",
        "Connection": "keep-alive",
        "Origin": "https://gofile.io",
        "Referer": "https://gofile.io/",
    }
    try:
        async with session.post(f"{API_BASE}/accounts", headers=headers) as response:
            payload = await response.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        raise GoFileError(f"Could not create a GoFile guest session: {exc}")
    if payload.get("status") != "ok" or not (payload.get("data") or {}).get("token"):
        raise GoFileError(f"GoFile could not create a guest session: {payload.get('status', 'unknown error')}")
    return payload["data"]["token"]


async def api_get(session: aiohttp.ClientSession, code: str, token: str, password_hash: str = ""):
    url = f"{API_BASE}/contents/{code}?cache=true"
    if password_hash:
        url += f"&password={password_hash}"
    time_slot = int(time.time()) // 14400
    salt = await get_website_salt(session, time_slot)
    raw = f"{USER_AGENT}::en-US::{token}::{time_slot}::{salt}"
    website_token = __import__("hashlib").sha256(raw.encode()).hexdigest()
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip, deflate, br",
        "Accept": "*/*",
        "Connection": "keep-alive",
        "Authorization": f"Bearer {token}",
        "X-Website-Token": website_token,
        "X-BL": "en-US",
        "Origin": "https://gofile.io",
        "Referer": "https://gofile.io/",
    }
    try:
        async with session.get(url, headers=headers) as response:
            payload = await response.json(content_type=None)
            if response.status == 429 or payload.get("status") == "error-rateLimit":
                raise GoFileError("GoFile rate limit reached. Please wait and try again.")
    except asyncio.TimeoutError:
        raise GoFileError("Timed out while contacting GoFile.")
    except aiohttp.ClientError as exc:
        raise GoFileError(f"Could not connect to GoFile: {exc}")
    except ValueError:
        raise GoFileError("GoFile returned an unreadable response.")
    status = payload.get("status", "")
    if status != "ok":
        messages = {
            "error-passwordRequired": "This GoFile link requires a password. Add it after the link as ::password.",
            "error-passwordWrong": "The GoFile password is incorrect.",
            "error-notFound": "This GoFile link was not found, expired, or is unavailable.",
            "error-notPublic": "This GoFile folder is not public.",
            "error-notPublic": "This GoFile content is not public.",
            "error-notFound": "This GoFile link was not found, expired, or is unavailable.",
            "error-notToken": "GoFile rejected the temporary guest session. Please retry.",
        }
        raise GoFileError(messages.get(status, f"GoFile API error: {status or 'unknown error'}"))
    return payload.get("data") or {}


async def collect_files(session, code, password=""):
    files = []
    total_size = 0
    token = await create_guest_token(session)
    password_hash = __import__("hashlib").sha256(password.encode("utf-8")).hexdigest() if password else ""

    async def walk(content_id, depth, folder_path=""):
        nonlocal total_size
        if depth > MAX_DEPTH:
            raise GoFileError(f"Folder nesting exceeds MAX_DEPTH={MAX_DEPTH}.")
        data = await api_get(session, content_id, token, password_hash if depth == 0 else "")
        if not data:
            return
        if data.get("type") == "file":
            nodes = [data]
        else:
            children = data.get("children") or {}
            nodes = list(children.values()) if isinstance(children, dict) else list(children)

        for node in nodes:
            kind = node.get("type")
            if kind == "folder":
                # Match WZML-X: do not recurse into private child folders.
                if node.get("public") is False:
                    continue
                child_id = node.get("id")
                if child_id:
                    await walk(child_id, depth + 1, os.path.join(folder_path, safe_filename(node.get("name"))))
            elif kind == "file":
                if len(files) >= MAX_FILES:
                    raise GoFileError(f"Folder contains more than MAX_FILES={MAX_FILES}.")
                size = int(float(node.get("size") or 0))
                item_name = safe_filename(node.get("name"))
                if size > MAX_FILE_MB * 1024 * 1024:
                    files.append({"skip": True, "name": item_name, "size": size})
                    continue
                link = node.get("link")
                if not link:
                    raise GoFileError(f"GoFile did not provide a download URL for {item_name}.")
                host = (urlparse(link).hostname or "").lower()
                if urlparse(link).scheme != "https" or not (host == "gofile.io" or host.endswith(".gofile.io")):
                    raise GoFileError("GoFile returned an unexpected download host; download stopped for safety.")
                display_name = os.path.join(folder_path, item_name) if folder_path else item_name
                files.append({"name": display_name, "size": size, "link": link})
                total_size += size

    await walk(code, 0)
    return files, total_size


async def download_one(session, item, destination, status_message):
    expected = int(item.get("size") or 0)
    downloaded = 0
    last_update = 0.0
    start = time.monotonic()
    async with session.get(item["link"], headers={"User-Agent": USER_AGENT}, allow_redirects=True) as resp:
        if resp.status != 200:
            raise GoFileError(f"Download failed for {item['name']} (HTTP {resp.status}).")
        final_host = (urlparse(str(resp.url)).hostname or "").lower()
        if not (final_host == "gofile.io" or final_host.endswith(".gofile.io")):
            raise GoFileError("Download redirected to an unexpected host; stopped for safety.")
        content_length = int(resp.headers.get("Content-Length") or expected or 0)
        if content_length > MAX_FILE_MB * 1024 * 1024:
            raise GoFileError(f"{item['name']} exceeds MAX_FILE_MB={MAX_FILE_MB}.")
        with open(destination, "wb") as out:
            async for chunk in resp.content.iter_chunked(256 * 1024):
                downloaded += len(chunk)
                if downloaded > MAX_FILE_MB * 1024 * 1024:
                    raise GoFileError(f"{item['name']} exceeded MAX_FILE_MB={MAX_FILE_MB} during download.")
                out.write(chunk)
                now = time.monotonic()
                if now - last_update >= STATUS_INTERVAL:
                    elapsed = max(now - start, 0.1)
                    speed = downloaded / elapsed / (1024 * 1024)
                    total = content_length or expected
                    pct = (downloaded / total * 100) if total else 0
                    try:
                        await status_message.edit_text(
                            f"⬇️ Downloading: {item['name']}\n"
                            f"Progress: {pct:.1f}%\n"
                            f"Downloaded: {downloaded / 1024 / 1024:.1f} MB\n"
                            f"Speed: {speed:.2f} MB/s"
                        )
                    except Exception:
                        pass
                    last_update = now
    if downloaded == 0:
        raise GoFileError(f"{item['name']} downloaded as an empty file.")
    return downloaded


async def upload_to_chat(bot, chat_id, file_path, caption):
    with open(file_path, "rb") as stream:
        await bot.send_document(
            chat_id=chat_id,
            document=stream,
            filename=Path(file_path).name,
            caption=caption[:1024],
            read_timeout=300,
            write_timeout=300,
            connect_timeout=30,
            pool_timeout=30,
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "👋 Send me a GoFile link (https://gofile.io/d/...).\n\n"
        "I can fetch single files and recursively process folders, then deliver each file "
        "to your PM and the configured TARGET_CHAT_ID.\n\n"
        "✅ Supports public single files and folders using GoFile's website access flow."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start(update, context)


async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    chat = update.effective_chat
    await update.effective_message.reply_text(
        f"Your user ID: `{user.id if user else 'unknown'}`\n"
        f"This chat ID: `{chat.id if chat else 'unknown'}`",
        parse_mode="Markdown",
    )


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not OWNER_ID or not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    await update.effective_message.reply_text(
        f"⚙️ Bot status\n"
        f"GoFile access: Free guest session\n"
        f"Target chat configured: {'Yes' if TARGET_CHAT_ID is not None else 'No'}\n"
        f"Per-file limit: {MAX_FILE_MB} MB\n"
        f"Max files per folder: {MAX_FILES}"
    )


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    if not message or not message.text:
        return
    code = extract_code(message.text)
    password = ""
    if code and "::" in code:
        code, password = code.split("::", 1)
    if not code:
        await message.reply_text("❌ Please send a valid GoFile link, such as https://gofile.io/d/ABC123.")
        return
    if TARGET_CHAT_ID is None:
        await message.reply_text("⚙️ Bot setup incomplete: TARGET_CHAT_ID is not configured.")
        return

    status_msg = await message.reply_text("🔎 Checking GoFile link...")
    timeout = aiohttp.ClientTimeout(total=None, connect=30, sock_read=180)
    connector = aiohttp.TCPConnector(limit=8, ttl_dns_cache=300)
    try:
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            files, total_size = await collect_files(session, code, password)
            if not files:
                raise GoFileError("No downloadable files were found in this GoFile link.")
            eligible = [f for f in files if not f.get("skip")]
            skipped = len(files) - len(eligible)
            await status_msg.edit_text(
                f"✅ Found {len(files)} file(s).\n"
                f"📦 Download size: {total_size / 1024 / 1024:.1f} MB\n"
                f"📤 Delivery: your PM + TARGET_CHAT_ID\n"
                f"⏳ Starting downloads..."
            )
            sent = 0
            failed = []
            with tempfile.TemporaryDirectory(prefix="gofile_bot_") as temp_dir:
                for index, item in enumerate(files, 1):
                    if item.get("skip"):
                        failed.append(f"{item['name']}: exceeds {MAX_FILE_MB} MB limit")
                        continue
                    await context.bot.send_chat_action(chat_id=message.chat_id, action=ChatAction.UPLOAD_DOCUMENT)
                    await status_msg.edit_text(f"⬇️ Downloading {index}/{len(files)}: {item['name']}")
                    relative_name = safe_filename(item["name"])
                    path = os.path.join(temp_dir, f"{index:03d}_{relative_name}")
                    try:
                        actual_size = await download_one(session, item, path, status_msg)
                        caption = (
                            f"📁 {item['name']}\n"
                            f"📦 {actual_size / 1024 / 1024:.2f} MB\n"
                            f"🔗 Source: https://gofile.io/d/{code}"
                        )
                        # Deliver to the requesting user in private chat.
                        if user:
                            try:
                                await upload_to_chat(context.bot, user.id, path, caption)
                            except Exception as exc:
                                failed.append(f"{item['name']}: PM delivery failed ({str(exc)[:120]})")
                        # Deliver to TARGET_CHAT_ID as requested; avoid duplicate if it is the same chat.
                        if TARGET_CHAT_ID != (user.id if user else None):
                            try:
                                await upload_to_chat(context.bot, TARGET_CHAT_ID, path, caption)
                            except Exception as exc:
                                failed.append(f"{item['name']}: target delivery failed ({str(exc)[:120]})")
                        sent += 1
                    except Exception as exc:
                        log.exception("File processing failed: %s", item["name"])
                        failed.append(f"{item['name']}: {str(exc)[:180]}")
                    finally:
                        try:
                            os.remove(path)
                        except OSError:
                            pass

            summary = f"🏁 Finished.\n✅ Processed: {sent}/{len(files)}"
            if skipped:
                summary += f"\n⏭️ Skipped (size limit): {skipped}"
            if failed:
                summary += "\n\n⚠️ Issues:\n" + "\n".join(f"• {x}" for x in failed[:12])
            await status_msg.edit_text(summary[:4000])
    except GoFileError as exc:
        await status_msg.edit_text(f"❌ {exc}")
    except Exception:
        log.exception("Unhandled link-processing error")
        await status_msg.edit_text("❌ An unexpected error occurred. Check Heroku logs for details.")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception("Telegram update error", exc_info=context.error)


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Set it in Heroku Config Vars.")
    if TARGET_CHAT_ID is None:
        raise RuntimeError("TARGET_CHAT_ID is missing. Set it in Heroku Config Vars.")
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("id", id_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
    app.add_error_handler(error_handler)
    log.info("Starting GoFile Telegram bot polling...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
