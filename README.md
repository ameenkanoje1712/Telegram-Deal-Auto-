# AK Pixel Deals — Auto-Cloner & Affiliate Replacer

An automated Telegram deals cloner and affiliate link converter built with **Telethon** (Userbot), **Flask**, and **SQLite**, featuring a local dark-mode Web Control Dashboard at `http://localhost:5000`.

## Features

- **No Admin Required in Source Channels:** Uses a Telethon Userbot session to monitor any public source Telegram channels (`@channel1`, `@channel2`, `@channel3`, etc.) in real time.
- **Dark-Mode Web Control Dashboard (`http://localhost:5000`):**
  - Manage Telegram API credentials and complete one-time OTP + 2FA login directly in the browser.
  - Add/remove source channels and configure your target channel (`@AK_PixelDeals` or `@mkPixelDeals`).
  - Toggle automation **Start / Stop** with live status indicator and real-time Server-Sent Events (SSE) activity feed.
  - Built-in **Test Link & Message Simulator** to preview URL expansion, ASIN extraction, EarnKaro conversion, and text cleanup before going live.
- **Smart Link Replacement Engine:**
  - Expands shortened URLs (`amzn.to`, `amzn.in`, `bit.ly`, `fkrt.it`, `ekaro.in`, `tinyurl.com`, `t.co`, etc.) including HTTP and HTML/JS interstitial redirects.
  - Materializes hidden Telegram hyperlink entities (`MessageEntityTextUrl`) so disguised `[Buy Now](...)` buttons are never missed.
  - **Amazon Links:** Strips existing affiliate/tracking parameters (`tag=`, `ref=`, `pd_rd_*`, etc.), extracts the ASIN, and builds a clean `https://www.amazon.in/dp/<ASIN>?tag=mkpixel-21` link (or preserves clean query params with your tag).
  - **Non-Amazon Links (Flipkart, Myntra, Ajio, etc.):** Strips existing affiliate params and converts via EarnKaro's converter API if an API token is configured, or applies your chosen fallback rule (`Skip`, `Keep Clean`, or `Keep Original`).
- **Text Cleanup & Media Forwarding:**
  - Downloads and reposts product photos/videos with cleaned captions (or link previews for text-only deals).
  - Strips source channel usernames, `@mentions`, and promo lines, and appends your custom footer (`Join @AK_PixelDeals for more loot!`).
- **Anti-Duplicate & Safety Filters:**
  - Stores seen ASINs and normalized product URLs in `deals.db` (SQLite) so identical deals shared across multiple channels are not reposted twice.
  - Configurable keyword blacklist (`rummy`, `betting`, `telegram.me/joinchat`, etc.) and configurable random delay (default `5–15` seconds) to mimic natural posting and avoid Telegram flood limits.

---

## Step 1: Get Your Telegram `API_ID` & `API_HASH`

1. Open [https://my.telegram.org](https://my.telegram.org) in your browser.
2. Log in using your Telegram **phone number** (with country code, e.g., `+919876543210`) and enter the confirmation code sent to your Telegram app.
3. Click **API development tools**.
4. Fill out the short form (App title and Short name can be anything, e.g., `AKPixelDeals`, Platform: `Desktop`) and click **Create application**.
5. Copy your **`App api_id`** (numeric) and **`App api_hash`** (32-character string).

> **Important:** Make sure the Telegram account you sign in with is an **Admin** (with permission to post messages) on your target channel (e.g., `@AK_PixelDeals`).

---

## Step 2: Install & Run on Windows

Open **PowerShell** or **Command Prompt** inside the project folder (`ak-pixel-deals-cloner`):

```powershell
# 1. Create a virtual environment (use `py -3` or the full Python 3.12 path if `python` opens Microsoft Store)
py -3 -m venv .venv

# 2. Activate the virtual environment
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt

# 4. Run the application
python app.py
```

*(If PowerShell blocks script activation, run `.\.venv\Scripts\python.exe app.py` directly without activating.)*

Then open your browser and go to:

```text
http://localhost:5000
```

---

## Step 3: One-Time Login & Configuration in the Web Dashboard

1. In the **Telegram API & Session Login** card:
   - Enter your `API ID`, `API Hash`, and `Phone Number` (e.g., `+919876543210`).
   - Click **Send OTP**.
   - Enter the verification code sent to your Telegram app (and your 2FA cloud password if enabled) and click **Verify & Sign In**.
   - Telethon saves your session locally to `ak_pixel_deals.session`, so you won't need to log in again on future restarts.
2. In **Source & Target Channels**:
   - Add 2–3+ public source channels (e.g., `@channel1`, `@channel2`, `@channel3`).
   - Set your Target Channel (e.g., `@AK_PixelDeals`).
3. In **Affiliate Link Engine**:
   - Verify your Amazon Associate Tag (`mkpixel-21`).
   - Optionally paste your **EarnKaro API Token** for Flipkart/Myntra/Ajio links, or choose a fallback rule.
4. Click **Save Settings** (saved automatically to `config.json`).
5. Click **Start Automation** in the top bar and monitor the **Live Activity Feed**!

---

## Project Files

- `app.py` — Flask web server, REST API, and SSE live-stream endpoint.
- `telegram_worker.py` — Background Telethon userbot thread, OTP/2FA login manager, and media/text reposter.
- `link_engine.py` — URL expansion, Amazon ASIN/tag rewriter, EarnKaro converter, blacklist & text cleaner.
- `config_manager.py` — Thread-safe `config.json` loader/saver with channel & input normalization.
- `database.py` — SQLite store (`deals.db`) for anti-duplicate deal tracking and persistent activity logs.
- `templates/index.html` — Dark-mode Web Control Dashboard.
- `requirements.txt` — Python package dependencies.
