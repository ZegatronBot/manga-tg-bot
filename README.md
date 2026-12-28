# Manga Telegram Bot

A deliberately small Telegram bot for **olympustaff.com**:

1. Send a manga title.
2. Tap the manga you want.
3. Tap a chapter.
4. Receive that chapter as a PDF in Telegram.

There is no GUI, account system, or database (a tiny HTTP health endpoint is
exposed only so free hosting can check the bot is alive).

## Requirements

- Python 3.10 or newer
- A Telegram bot token from [@BotFather](https://t.me/BotFather)

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create a bot with **@BotFather** (`/newbot`), then set the token in the same
terminal.

PowerShell:

```powershell
$env:BOT_TOKEN = "123456789:your-token-here"
python src/main.py
```

Command Prompt:

```bat
set BOT_TOKEN=123456789:your-token-here
python src/main.py
```

macOS / Linux:

```bash
export BOT_TOKEN="123456789:your-token-here"
python src/main.py
```

Open the bot in Telegram, press **Start**, and send a manga title. Press
`Ctrl+C` in the terminal to stop the bot.

## Free hosting on Render (no card)

Render's [free plan](https://render.com/docs/free) has no free background
workers, so the bot runs as a **free web service**. It still uses Telegram long
polling, and also serves a tiny HTTP endpoint on `$PORT` (`/healthz`). Every 10
minutes it pings its own public URL (`RENDER_EXTERNAL_URL`) so Render does not
spin the service down after 15 minutes without inbound traffic.

Free service limits:

- **$0/month and no credit card required.**
- 0.1 CPU, 512 MB RAM, and 750 free instance hours per workspace per month.
  One always-on service uses at most ~744 hours in a 31-day month, so keep
  only one free service.
- A free web service needs about one minute to wake if it ever spins down, and
  its local files are lost on redeploy or spin-down. The bot keeps state in
  memory and writes each PDF to a temporary folder, so this is fine; old
  inline buttons stop working after any restart.
- Render may suspend a free service for unusually high outbound traffic. A
  few small keep-alive pings per hour are well below that.

The deployment is described in [`render.yaml`](render.yaml) and deployed from
the public GitHub repository **`ZegatronBot/manga-tg-bot`**. The bot token is
**not** in the repository: Render stores it as a secret environment variable.

1. Create the Blueprint from the repository (Render CLI or Dashboard):

   ```powershell
   render blueprints create --repo https://github.com/ZegatronBot/manga-tg-bot
   ```

2. Enter the bot token when Render asks for `BOT_TOKEN` (it is marked
   `sync: false` in `render.yaml`), then approve the Blueprint:

   ```powershell
   render blueprints approve <blueprint-id>
   ```

3. After changing the code, push and trigger a manual deploy (public repos do
   not support auto-deploy):

   ```powershell
   git add -A
   git commit -m "Update bot"
   git push
   render deploys create manga-tg-bot --wait
   ```

4. Check the logs:

   ```powershell
   render logs -r manga-tg-bot --tail
   ```

The logs show `Health server listening on 0.0.0.0:<port>` followed by
`Manga bot is running. Press Ctrl+C to stop.` The optional
[`Dockerfile`](Dockerfile) is not used by Render's Python runtime but still
works for local/other container hosting.

## How it works

- **Search** uses the existing scraper: `/search?keyword=<query>`.
- **Chapters** start with the newest 40 chapters. Use **Older**, **Newer**, and
  **Load older chapters** to move through the full chapter list.
- **Download** fetches one chapter's page images and builds one PDF. Files over
  Telegram's 50 MB bot upload limit are rejected before upload.
- **Compression** is on by default through the existing image proxy, keeping
  PDFs smaller for Telegram.
- **State** is kept in memory. After restarting the bot, old inline buttons
  stop working; send the manga title again to get fresh buttons.

When it is running, the terminal prints:

```text
Manga bot is running. Press Ctrl+C to stop.
```

## Tests

The tests do not need a Telegram token or network access:

```bash
python -m pytest -q
```

## Project layout

```text
src/
├── main.py                              # the entire Telegram bot
└── agents/
    ├── api_integration/
    │   ├── client.py                    # search, details, chapters, page URLs
    │   └── image_proxy.py               # image compression and fallback
    └── download_manager/
        └── download_manager.py          # PDF writer and chapter downloader
tests/
├── test_bot.py                          # offline bot-flow tests
└── test_core.py                         # scraper, PDF, and proxy tests
render.yaml                              # Render Blueprint (free web service)
Dockerfile                               # optional container image
```

The only bot states and callbacks live in `src/main.py`. The existing scraper
and PDF downloader are reused as libraries.
