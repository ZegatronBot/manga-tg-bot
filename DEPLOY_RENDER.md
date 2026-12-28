# Deploying to Render (free, no card)

This bot runs on Render's **Free** web service plan as a single always-on
Python process. There is no database and no persistent storage.

## How it stays awake

- `src/main.py` runs Telegram long polling **and** a tiny HTTP server on
  `$PORT` (Render's default is `10000`). `GET /healthz` returns `200 ok`.
- Render spins down free web services after 15 minutes without inbound HTTP
  traffic. Every 10 minutes the bot sends a request to its own public URL
  (`RENDER_EXTERNAL_URL`, set automatically by Render) to reset that timer.
- Set `KEEPALIVE_URL` to override the URL that is pinged, or
  `KEEPALIVE_INTERVAL` to change the interval in seconds (default `600`,
  keep it below 900).
- `PORT` unset locally means no HTTP server is started, so local runs behave
  exactly as before.

## Files

- `render.yaml` — Blueprint: free web service, Python runtime, region
  `frankfurt`, build `pip install -r requirements.txt`, start
  `python src/main.py`, health check `/healthz`, `PYTHON_VERSION=3.11.11`.
- `.gitignore` excludes `.env`; `BOT_TOKEN` is never committed and is set as a
  secret environment variable in Render (`sync: false` in `render.yaml`).

## First deploy

The code is pushed to the public GitHub repository
`https://github.com/ZegatronBot/manga-tg-bot`.

1. Install the Render CLI (Windows): download the `windows_amd64` zip from
   <https://github.com/render-oss/cli/releases>, extract `render.exe`, and put
   it on `PATH`.

2. Log in (opens the browser):

   ```powershell
   render login
   ```

   Alternatively create an API key in the Render Dashboard
   (<https://dashboard.render.com/u/settings?add-api-key>) and set
   `RENDER_API_KEY` in the terminal.

3. Validate and create the Blueprint:

   ```powershell
   render blueprints validate render.yaml
   render blueprints create --repo https://github.com/ZegatronBot/manga-tg-bot
   ```

4. Fill in `BOT_TOKEN` in the manual env vars file the CLI writes
   (`~/.render/state/manual-env-vars/<blueprint-id>.json`), or paste the token
   when the Dashboard asks, then approve:

   ```powershell
   render blueprints approve <blueprint-id>
   ```

5. Watch logs until you see:

   ```text
   Health server listening on 0.0.0.0:10000
   Manga bot is running. Press Ctrl+C to stop.
   ```

## Updating

```powershell
git add -A
git commit -m "Update bot"
git push
render deploys create manga-tg-bot --wait
```

Public repositories do not support Render auto-deploys, so run the manual
deploy after each push.

## Free plan notes

- **750 free instance hours per workspace per month**: one always-on service
  uses ~744 hours in a 31-day month. Do not add a second free service.
- **No card required**; if you exhaust included bandwidth without a payment
  method, Render suspends free services until the next month instead of
  billing you.
- Spin-down wakes take ~1 minute; old inline buttons expire on any restart
  because state is in memory.
