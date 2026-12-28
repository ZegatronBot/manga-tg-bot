"""Offline tests for the Telegram bot flow (no Telegram or site access)."""

import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import main as bot_module  # noqa: E402
from agents.api_integration.client import Chapter, Manga  # noqa: E402


def buttons(markup):
    return [button for row in markup.inline_keyboard for button in row]


def callback_query(data):
    query = SimpleNamespace(
        data=data,
        message=SimpleNamespace(chat_id=1, message_id=2),
    )
    query.answer = AsyncMock()
    return query


class FakeAPI:
    def __init__(self):
        self.search_results = []
        self.pages = {}
        self.chapter_calls = []

    def search(self, query):
        return list(self.search_results)

    def get_chapters(self, slug, all_chapters=False, progress=None, page=1):
        self.chapter_calls.append((slug, page))
        return list(self.pages.get(page, []))


class FakeDownloader:
    size = None

    def __init__(self, api, work_dir):
        self.work_dir = work_dir

    def download(self, slug, chapter, dest_path, progress=None, fmt="pdf"):
        with open(dest_path, "wb") as handle:
            handle.write(b"%PDF-1.4 fake chapter")
        size = self.size if self.size is not None else os.path.getsize(dest_path)
        return {"success": True, "size": size, "error": None}


class BotFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = FakeAPI()
        self.manga = Manga(
            {"id": "test-manga", "title": "Test Manga", "chapter_count": 20}
        )
        self.api.search_results = [self.manga]
        self.api.pages = {
            1: [Chapter({"chapter_number": n}) for n in range(11, 21)],
            2: [Chapter({"chapter_number": n}) for n in range(1, 11)],
        }
        self.bot = bot_module.MangaTelegramBot("123:test", api=self.api)
        self.telegram = MagicMock()
        self.telegram.send_chat_action = AsyncMock()
        self.telegram.edit_message_text = AsyncMock()
        self.telegram.send_message = AsyncMock()
        self.telegram.send_document = AsyncMock()
        self.context = SimpleNamespace(bot=self.telegram)

    async def open_first_manga(self):
        message = SimpleNamespace(chat_id=1, text="test")
        message.reply_text = AsyncMock()
        await self.bot.search(SimpleNamespace(message=message), self.context)

        search_markup = message.reply_text.await_args.kwargs["reply_markup"]
        search_token = buttons(search_markup)[0].callback_data.split(":")[1]
        query = callback_query(f"s:{search_token}:0")
        await self.bot.choose_manga(
            SimpleNamespace(callback_query=query), self.context
        )

        view_markup = self.telegram.edit_message_text.await_args.kwargs[
            "reply_markup"
        ]
        view_token = buttons(view_markup)[0].callback_data.split(":")[1]
        return view_token, view_markup

    async def test_search_returns_manga_buttons(self):
        message = SimpleNamespace(chat_id=1, text="test")
        message.reply_text = AsyncMock()
        await self.bot.search(SimpleNamespace(message=message), self.context)

        call = message.reply_text.await_args
        self.assertEqual(call.args[0], 'Results for "test":')
        found = buttons(call.kwargs["reply_markup"])
        self.assertEqual(len(found), 1)
        self.assertIn("Test Manga", found[0].text)
        self.assertTrue(found[0].callback_data.startswith("s:"))

    async def test_search_without_results_says_so(self):
        self.api.search_results = []
        message = SimpleNamespace(chat_id=1, text="nothing")
        message.reply_text = AsyncMock()
        await self.bot.search(SimpleNamespace(message=message), self.context)

        call = message.reply_text.await_args
        self.assertIn("No manga found", call.args[0])
        self.assertNotIn("reply_markup", call.kwargs)

    async def test_pick_manga_shows_latest_chapters_first(self):
        view_token, markup = await self.open_first_manga()
        labels = [button.text for button in buttons(markup)]
        self.assertEqual(
            labels[:8], [f"Ch. {n}" for n in range(20, 12, -1)]
        )
        self.assertIn("Older ▶", labels)
        chapter_buttons = [
            button
            for button in buttons(markup)
            if button.callback_data.startswith("d:")
        ]
        self.assertEqual(
            chapter_buttons[0].callback_data, f"d:{view_token}:0"
        )

    async def test_load_older_appends_next_site_page(self):
        view_token, _ = await self.open_first_manga()
        query = callback_query(f"v:{view_token}:8")
        await self.bot.view_page(SimpleNamespace(callback_query=query), self.context)

        last_markup = self.telegram.edit_message_text.await_args.kwargs[
            "reply_markup"
        ]
        load_buttons = [
            button
            for button in buttons(last_markup)
            if button.callback_data == f"o:{view_token}"
        ]
        self.assertEqual(len(load_buttons), 1)

        query = callback_query(f"o:{view_token}")
        await self.bot.load_older(SimpleNamespace(callback_query=query), self.context)

        view = self.bot.state.get_view(view_token)
        self.assertEqual(
            [chapter.chapter_number for chapter in view.chapters],
            list(range(20, 0, -1)),
        )
        self.assertFalse(view.has_more)
        self.assertIn(("test-manga", 2), self.api.chapter_calls)
        last_markup = self.telegram.edit_message_text.await_args.kwargs[
            "reply_markup"
        ]
        self.assertFalse(
            any(
                button.callback_data == f"o:{view_token}"
                for button in buttons(last_markup)
            )
        )

    async def test_choose_chapter_sends_pdf_document(self):
        view_token, _ = await self.open_first_manga()
        query = callback_query(f"d:{view_token}:0")
        with patch.object(bot_module, "ChapterDownloader", FakeDownloader):
            await self.bot.download_chapter(
                SimpleNamespace(callback_query=query), self.context
            )

        self.telegram.send_document.assert_awaited_once()
        kwargs = self.telegram.send_document.await_args.kwargs
        self.assertEqual(kwargs["filename"], "Test Manga_Ch_0020.pdf")
        self.assertIn("Chapter 20", kwargs["caption"])
        self.assertTrue(kwargs["document"].closed)
        self.assertIn("Downloading chapter 20", query.answer.await_args.args[0])

    async def test_oversized_pdf_is_not_uploaded(self):
        view_token, _ = await self.open_first_manga()
        query = callback_query(f"d:{view_token}:0")
        oversized = bot_module.TELEGRAM_UPLOAD_LIMIT + 1
        with patch.object(bot_module, "ChapterDownloader", FakeDownloader), patch.object(
            FakeDownloader, "size", oversized
        ):
            await self.bot.download_chapter(
                SimpleNamespace(callback_query=query), self.context
            )

        self.telegram.send_document.assert_not_awaited()
        text = self.telegram.send_message.await_args.kwargs["text"]
        self.assertIn("50 MB", text)

    async def test_expired_search_alert(self):
        query = callback_query("s:missing:0")
        await self.bot.choose_manga(
            SimpleNamespace(callback_query=query), self.context
        )
        self.assertTrue(query.answer.await_args.kwargs["show_alert"])

    async def test_health_server_answers_and_keepalive_ping(self):
        server = await bot_module.start_health_server(0, host="127.0.0.1")
        port = server.sockets[0].getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await writer.drain()
            response = await reader.read()
            writer.close()
            await writer.wait_closed()
            self.assertTrue(response.startswith(b"HTTP/1.1 200 OK"))
            self.assertTrue(response.endswith(b"ok"))

            self.assertTrue(
                await asyncio.to_thread(
                    bot_module._ping_url, f"http://127.0.0.1:{port}/healthz"
                )
            )
        finally:
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    unittest.main()
