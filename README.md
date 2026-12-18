# Leech Speed Tester Bot

A private Telegram bot for comparing `wget`, `curl`, and `aria2c` download
speeds, then measuring a Telegram document upload using the fastest successful
download engine.

The upload measurement downloads the selected test file again, sends it to the
authorized user's private chat, and removes the local temporary file afterward.
Use only files and URLs you are authorized to access and transfer.

## Requirements

- Python 3.9 or newer
- `wget`, `curl`, and `aria2c` available on `PATH`
- Telegram API credentials and a bot token

On Windows, install the external download tools separately and ensure they are
available on `PATH`. The included notebook installs them in Google Colab.

## Setup

1. Copy `.env.example` to `.env`.
2. Set `API_ID`, `API_HASH`, `BOT_TOKEN`, and `ADMIN_ID`. `OWNER_ID` is accepted
   as a legacy alternative to `ADMIN_ID`.
3. Optionally adjust the download limits and test URLs in `.env`.
4. Install Python dependencies and start the bot:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   python main.py
   ```

Open a private chat with the bot and send `/start`. The bot is restricted to
the configured admin and allowed user IDs.

## Commands

- `/test` — choose a test URL and download engine, then run the benchmark
- `/status` — view the current session state
- `/cancel` — request cancellation of the current test
- `/help` — show bot instructions

The `leech_speed_bot.ipynb` notebook provides a Google Colab setup. It does not
keep the Colab runtime awake; follow the runtime's normal usage limits.

## Configuration and safety

Never commit `.env`; it contains private credentials and is excluded by
`.gitignore`. Keep test URLs within the configured size and timeout limits.
Temporary download files are removed after the upload test.
