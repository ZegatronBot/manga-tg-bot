# Agents Guide

## Current Project

A minimal Telegram bot for searching **olympustaff.com**, choosing a manga and
chapter, and receiving one PDF per chapter.

## Commands

```powershell
# Run the bot (token required)
$env:BOT_TOKEN = "123456789:your-token-here"
python src/main.py

# Offline tests
python -m pytest -q

# Optional live downloader tests (network; can be slow)
$env:LIVE = "1"
python -m pytest tests/test_core.py -q
```

## Layout

- `src/main.py` — all Telegram handlers, keyboards, state, and callback routing.
- `src/agents/api_integration/client.py` — existing scraper for search, chapter
  lists, and page-image URLs.
- `src/agents/api_integration/image_proxy.py` — image compression with direct
  download fallback.
- `src/agents/download_manager/download_manager.py` — PDF creation and chapter
  downloading.
- `tests/test_bot.py` — offline bot-flow tests with fake Telegram objects and a
  fake API.
- `tests/test_core.py` — scraper, PDF, and image-proxy tests.
- `Dockerfile`, `.dockerignore` — Railway deployment for the bot.

## Guidelines

- Keep the bot simple: one chapter per request, PDF only, no GUI or database.
- Put blocking scraper/download work behind `asyncio.to_thread`.
- Never commit a bot token. Read it from `BOT_TOKEN` only.
- Keep Telegram-facing text plain (no user-supplied text as parse mode).
- Update `tests/test_bot.py` when changing callback data or the bot flow.
- Existing downloader/download-manager tests must keep passing.
