#!/usr/bin/env python3
"""Minimal Telegram bot for olympustaff.com.

Send a manga title -> pick a result -> pick a chapter -> receive a PDF.

Run with:
    set BOT_TOKEN=123456:your-token-here
    python src/main.py

Set PORT to expose a tiny health endpoint (Render web services) and
RENDER_EXTERNAL_URL (or KEEPALIVE_URL) to keep a free Render service awake.
"""

import asyncio
import contextlib
import logging
import os
import secrets
import shutil
import signal
import sys
import tempfile
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, List, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# Make the existing `agents` package importable when run as a plain script.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agents.api_integration.client import APIManager, Chapter, Manga  # noqa: E402
from agents.download_manager.download_manager import (  # noqa: E402
    ChapterDownloader,
    format_number,
    format_size,
    safe_name,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("manga-bot")

MAX_SEARCH_RESULTS = 8
CHAPTERS_PER_PAGE = 8
MAX_SAVED_SEARCHES = 500
MAX_SAVED_VIEWS = 500
TELEGRAM_UPLOAD_LIMIT = 50 * 1024 * 1024

# Render's free web services spin down after 15 minutes without inbound
# traffic. Pinging our own public URL every 10 minutes keeps the bot awake.
KEEPALIVE_INTERVAL = 600
KEEPALIVE_RETRY_INTERVAL = 60
HEALTH_RESPONSE = (
    b"HTTP/1.1 200 OK\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"Content-Length: 2\r\n"
    b"Connection: close\r\n"
    b"\r\n"
    b"ok"
)

WELCOME = (
    "Send me a manga title to search olympustaff.com.\n"
    "Pick a result, then pick a chapter, and I'll send it as a PDF.\n\n"
    "Commands: /start, /help"
)


def clip(text: str, limit: int) -> str:
    """Shorten text for a Telegram button or caption."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


async def _handle_health_request(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Answer Render health checks and keep-alive pings with a tiny 200 OK."""
    try:
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    except (
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
        asyncio.TimeoutError,
        ConnectionError,
    ):
        pass
    try:
        writer.write(HEALTH_RESPONSE)
        await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


async def start_health_server(port: int, host: str = "0.0.0.0") -> asyncio.Server:
    """Start the minimal HTTP server Render expects on $PORT."""
    return await asyncio.start_server(_handle_health_request, host, port)


def _ping_url(url: str) -> bool:
    """Fetch the service's own URL once; runs in a worker thread."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "manga-bot-keepalive"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            response.read(64)
            return 200 <= response.status < 400
    except Exception as exc:  # network errors must never stop the bot
        logger.warning("Keep-alive ping failed: %s", exc)
        return False


async def _keepalive_loop(
    url: str, stop_event: asyncio.Event, interval: float = KEEPALIVE_INTERVAL
) -> None:
    """Ping our public URL so Render's free web service does not spin down."""
    while not stop_event.is_set():
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        if stop_event.is_set():
            return
        if await asyncio.to_thread(_ping_url, url):
            logger.info("Keep-alive ping ok: %s", url)
        else:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    stop_event.wait(), timeout=KEEPALIVE_RETRY_INTERVAL
                )


@dataclass
class ChapterView:
    """Chapters loaded for one manga result, newest first."""

    manga: Manga
    chapters: List[Chapter]
    next_page: int = 2
    has_more: bool = True
    offset: int = 0


class BotState:
    """Small in-memory store behind the inline button tokens."""

    def __init__(self, api: APIManager):
        self.api = api
        self.searches: "OrderedDict[str, List[Manga]]" = OrderedDict()
        self.views: "OrderedDict[str, ChapterView]" = OrderedDict()

    @staticmethod
    def _new_token(store: Dict) -> str:
        while True:
            token = secrets.token_urlsafe(6)
            if token not in store:
                return token

    @staticmethod
    def _trim(store: "OrderedDict[str, object]", limit: int) -> None:
        while len(store) > limit:
            store.popitem(last=False)

    def remember_search(self, results: List[Manga]) -> str:
        token = self._new_token(self.searches)
        self.searches[token] = results
        self._trim(self.searches, MAX_SAVED_SEARCHES)
        return token

    def get_search(self, token: str) -> Optional[List[Manga]]:
        results = self.searches.get(token)
        if results is not None:
            self.searches.move_to_end(token)
        return results

    def remember_view(self, view: ChapterView) -> str:
        token = self._new_token(self.views)
        self.views[token] = view
        self._trim(self.views, MAX_SAVED_VIEWS)
        return token

    def get_view(self, token: str) -> Optional[ChapterView]:
        view = self.views.get(token)
        if view is not None:
            self.views.move_to_end(token)
        return view


class MangaTelegramBot:
    """All bot handlers and the small amount of state they need."""

    def __init__(self, token: str, api: Optional[APIManager] = None):
        self.state = BotState(api or APIManager())
        self.download_lock = asyncio.Lock()
        self.view_lock = asyncio.Lock()
        self.application = (
            Application.builder().token(token).concurrent_updates(True).build()
        )
        self._register_handlers()

    def _register_handlers(self) -> None:
        self.application.add_handler(
            CommandHandler(["start", "help"], self.welcome)
        )
        self.application.add_handler(
            MessageHandler(filters.COMMAND, self.unknown_command)
        )
        self.application.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, self.search)
        )
        self.application.add_handler(
            CallbackQueryHandler(self.choose_manga, pattern=r"^s:")
        )
        self.application.add_handler(
            CallbackQueryHandler(self.view_page, pattern=r"^v:")
        )
        self.application.add_handler(
            CallbackQueryHandler(self.load_older, pattern=r"^o:")
        )
        self.application.add_handler(
            CallbackQueryHandler(self.download_chapter, pattern=r"^d:")
        )

    # ------------------------------------------------------------------ messages
    async def welcome(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message:
            await update.message.reply_text(WELCOME)

    async def unknown_command(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if update.message:
            await update.message.reply_text(
                "Send a manga title to search, or use /help."
            )

    async def search(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        if message is None or message.text is None:
            return

        query = message.text.strip()
        if not query:
            await message.reply_text("Send a manga title to search.")
            return
        if len(query) > 100:
            await message.reply_text(
                "That title is too long. Please use 100 characters or fewer."
            )
            return

        await context.bot.send_chat_action(
            chat_id=message.chat_id, action=ChatAction.TYPING
        )
        results = await asyncio.to_thread(self.state.api.search, query)
        if not results:
            await message.reply_text(
                f'No manga found for "{query}". Try a different or shorter title.'
            )
            return

        results = results[:MAX_SEARCH_RESULTS]
        token = self.state.remember_search(results)
        await message.reply_text(
            f'Results for "{query}":',
            reply_markup=self._search_markup(token, results),
        )

    # ------------------------------------------------------------------ keyboards
    @staticmethod
    def _search_markup(token: str, results: List[Manga]) -> InlineKeyboardMarkup:
        rows = []
        for index, manga in enumerate(results):
            label = clip(manga.title, 40)
            if manga.chapter_count:
                label += f" · {manga.chapter_count} ch"
            rows.append(
                [
                    InlineKeyboardButton(
                        label, callback_data=f"s:{token}:{index}"
                    )
                ]
            )
        return InlineKeyboardMarkup(rows)

    @staticmethod
    def _chapter_markup(
        token: str, view: ChapterView, offset: int
    ) -> InlineKeyboardMarkup:
        page = view.chapters[offset : offset + CHAPTERS_PER_PAGE]
        rows = []
        for start in range(0, len(page), 2):
            rows.append(
                [
                    InlineKeyboardButton(
                        f"Ch. {chapter.chapter_number}",
                        callback_data=f"d:{token}:{offset + start + i}",
                    )
                    for i, chapter in enumerate(page[start : start + 2])
                ]
            )

        navigation = []
        if offset > 0:
            navigation.append(
                InlineKeyboardButton(
                    "◀ Newer",
                    callback_data=f"v:{token}:{max(0, offset - CHAPTERS_PER_PAGE)}",
                )
            )
        if offset + CHAPTERS_PER_PAGE < len(view.chapters):
            navigation.append(
                InlineKeyboardButton(
                    "Older ▶",
                    callback_data=f"v:{token}:{offset + CHAPTERS_PER_PAGE}",
                )
            )
        if navigation:
            rows.append(navigation)
        if view.has_more and offset + CHAPTERS_PER_PAGE >= len(view.chapters):
            rows.append(
                [
                    InlineKeyboardButton(
                        "Load older chapters", callback_data=f"o:{token}"
                    )
                ]
            )
        return InlineKeyboardMarkup(rows)

    @staticmethod
    async def _edit(
        bot,
        chat_id: int,
        message_id: int,
        text: str,
        markup: Optional[InlineKeyboardMarkup] = None,
    ) -> None:
        try:
            await bot.edit_message_text(
                text=text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=markup,
            )
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    async def _show_view(
        self, bot, chat_id: int, message_id: int, token: str, offset: int
    ) -> bool:
        view = self.state.get_view(token)
        if view is None or not view.chapters:
            return False

        offset = max(0, min(offset, len(view.chapters) - 1))
        view.offset = offset
        page = view.chapters[offset : offset + CHAPTERS_PER_PAGE]
        first = page[0].chapter_number
        last = page[-1].chapter_number
        span = str(first) if first == last else f"{first}–{last}"
        await self._edit(
            bot,
            chat_id,
            message_id,
            f"{view.manga.title}\n\nChoose a chapter ({span}, newest first):",
            self._chapter_markup(token, view, offset),
        )
        return True

    # ------------------------------------------------------------------ callbacks
    async def choose_manga(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        query = update.callback_query
        if query is None:
            return

        parts = (query.data or "").split(":")
        manga = None
        if len(parts) == 3:
            results = self.state.get_search(parts[1])
            try:
                manga = results[int(parts[2])] if results else None
            except (ValueError, IndexError):
                manga = None
        if manga is None:
            await query.answer(
                "This search has expired. Send the manga name again.",
                show_alert=True,
            )
            return

        await query.answer("Loading chapters…")
        if query.message is None:
            return
        chat_id = query.message.chat_id
        message_id = query.message.message_id

        await self._edit(
            context.bot,
            chat_id,
            message_id,
            f"Loading chapters for {clip(manga.title, 80)}…",
        )
        chapters = await asyncio.to_thread(self.state.api.get_chapters, manga.id)
        if not chapters:
            await self._edit(
                context.bot,
                chat_id,
                message_id,
                f"No chapters found for {clip(manga.title, 80)}. Please try again later.",
            )
            return

        latest_first = list(reversed(chapters))
        has_more = (
            manga.chapter_count <= 0 or len(latest_first) < manga.chapter_count
        )
        view = ChapterView(manga=manga, chapters=latest_first, has_more=has_more)
        token = self.state.remember_view(view)
        await self._show_view(context.bot, chat_id, message_id, token, 0)

    async def view_page(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        query = update.callback_query
        if query is None:
            return
        parts = (query.data or "").split(":")
        view = self.state.get_view(parts[1]) if len(parts) == 3 else None
        if view is None or query.message is None:
            await query.answer(
                "This chapter list has expired. Search again.", show_alert=True
            )
            return

        try:
            offset = int(parts[2])
        except ValueError:
            offset = 0
        await query.answer()
        await self._show_view(
            context.bot,
            query.message.chat_id,
            query.message.message_id,
            parts[1],
            offset,
        )

    async def load_older(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        query = update.callback_query
        if query is None:
            return
        parts = (query.data or "").split(":")
        view = self.state.get_view(parts[1]) if len(parts) == 2 else None
        if view is None or query.message is None:
            await query.answer(
                "This chapter list has expired. Search again.", show_alert=True
            )
            return

        await query.answer("Loading older chapters…")
        chat_id = query.message.chat_id
        message_id = query.message.message_id
        token = parts[1]

        async with self.view_lock:
            if not view.has_more:
                await self._show_view(
                    context.bot, chat_id, message_id, token, view.offset
                )
                return

            start = len(view.chapters)
            batch = await asyncio.to_thread(
                self.state.api.get_chapters, view.manga.id, page=view.next_page
            )
            if not batch:
                view.has_more = False
                await self._show_view(
                    context.bot, chat_id, message_id, token, view.offset
                )
                return

            known = {chapter.chapter_number for chapter in view.chapters}
            fresh = [c for c in batch if c.chapter_number not in known]
            if fresh:
                view.chapters.extend(reversed(fresh))
                view.next_page += 1
                if (
                    view.manga.chapter_count
                    and len(view.chapters) >= view.manga.chapter_count
                ):
                    view.has_more = False
                # Continue where the old last page stopped.
                next_offset = start - (start % CHAPTERS_PER_PAGE)
            else:
                view.has_more = False
                next_offset = view.offset

            await self._show_view(
                context.bot, chat_id, message_id, token, next_offset
            )

    async def download_chapter(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        query = update.callback_query
        if query is None:
            return
        parts = (query.data or "").split(":")
        view = self.state.get_view(parts[1]) if len(parts) == 3 else None
        chapter = None
        if view is not None:
            try:
                chapter = view.chapters[int(parts[2])]
            except (ValueError, IndexError):
                chapter = None
        if view is None or chapter is None or query.message is None:
            await query.answer(
                "This chapter button has expired. Search again.", show_alert=True
            )
            return

        await query.answer(f"Downloading chapter {chapter.chapter_number} as PDF…")
        chat_id = query.message.chat_id

        async with self.download_lock:
            temp_dir = tempfile.mkdtemp(prefix="manga-bot-")
            try:
                await context.bot.send_chat_action(
                    chat_id=chat_id, action=ChatAction.UPLOAD_DOCUMENT
                )
                filename, path, size = await asyncio.to_thread(
                    self._build_pdf, view, chapter, temp_dir
                )
                if size > TELEGRAM_UPLOAD_LIMIT:
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=(
                            f"Chapter {chapter.chapter_number} is {format_size(size)}, "
                            "which is over Telegram's 50 MB bot upload limit."
                        ),
                    )
                    return
                with open(path, "rb") as pdf_file:
                    await context.bot.send_document(
                        chat_id=chat_id,
                        document=pdf_file,
                        filename=filename,
                        caption=(
                            f"{clip(view.manga.title, 100)} — "
                            f"Chapter {chapter.chapter_number}"
                        ),
                        write_timeout=180,
                        read_timeout=180,
                    )
            except Exception as exc:
                logger.exception("Chapter %s download failed", chapter.chapter_number)
                with contextlib.suppress(Exception):
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=(
                            f"Could not download chapter {chapter.chapter_number}. "
                            f"Please try again later.\n\n{exc}"
                        ),
                    )
            finally:
                shutil.rmtree(temp_dir, ignore_errors=True)

    def _build_pdf(self, view: ChapterView, chapter: Chapter, temp_dir: str):
        """Runs in a worker thread: download one chapter and write its PDF."""
        filename = (
            f"{safe_name(view.manga.title)}_Ch_"
            f"{format_number(chapter.chapter_number)}.pdf"
        )
        path = os.path.join(temp_dir, filename)
        downloader = ChapterDownloader(
            self.state.api, work_dir=os.path.join(temp_dir, "work")
        )
        result = downloader.download(view.manga.id, chapter, path, fmt="pdf")
        if not result["success"]:
            raise RuntimeError(result.get("error") or "PDF download failed")
        return filename, path, int(result["size"])

    async def _run_async(self) -> None:
        port_text = os.getenv("PORT", "").strip()
        port = int(port_text) if port_text else 0
        public_url = (
            os.getenv("KEEPALIVE_URL")
            or os.getenv("RENDER_EXTERNAL_URL")
            or ""
        ).strip()

        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.add_signal_handler(sig, stop_event.set)

        health_server = None
        keepalive_task = None
        initialized = False
        started = False
        try:
            if port:
                health_server = await start_health_server(port)
                logger.info("Health server listening on 0.0.0.0:%s", port)
            await self.application.initialize()
            initialized = True
            await self.application.start()
            started = True
            if public_url:
                keepalive_task = asyncio.create_task(
                    _keepalive_loop(public_url, stop_event)
                )
            await self.application.updater.start_polling()
            print("Manga bot is running. Press Ctrl+C to stop.", flush=True)
            await stop_event.wait()
        finally:
            if keepalive_task is not None:
                keepalive_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await keepalive_task
            if health_server is not None:
                health_server.close()
                await health_server.wait_closed()
            if self.application.updater and self.application.updater.running:
                await self.application.updater.stop()
            if started:
                await self.application.stop()
            if initialized:
                await self.application.shutdown()

    def run(self) -> None:
        asyncio.run(self._run_async())


def main() -> int:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        print(
            "BOT_TOKEN is not set. Create a bot with @BotFather, then set "
            "BOT_TOKEN to the token it gives you.",
            file=sys.stderr,
        )
        return 1

    # Render sets PORT for web services (health checks) and
    # RENDER_EXTERNAL_URL for the keep-alive self-ping.
    port = os.getenv("PORT")
    if port:
        print(f"PORT={port} (health endpoint + Telegram polling)", flush=True)

    try:
        MangaTelegramBot(token).run()
    except KeyboardInterrupt:
        return 0
    except TelegramError as exc:
        print(f"Telegram error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
