# Telegram Upload Benchmark Bot

A private Telegram bot that uploads the same generated test file using the Bot
API and Telethon/MTProto, then reports elapsed time and MiB/s for each method.

The test size is capped at 45 MiB so both methods use the same file size below
the standard Bot API upload limit. Each run sends two files to the private chat:
one through each upload method. `/bench 10 3` therefore sends six test files.

## Setup on Windows

1. Create a bot with [@BotFather](https://t.me/BotFather).
2. Get `API_ID` and `API_HASH` from [my.telegram.org](https://my.telegram.org).
3. Find your Telegram numeric user ID and place it in `ADMIN_USER_ID`.
4. In PowerShell, from this folder:

   ```powershell
   py -3 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   Copy-Item .env.example .env
   ```

5. Add the values to `.env`, then start the bot:

   ```powershell
   python bot.py
   ```

6. Open a private chat with the bot and send `/bench 10` or `/bench 10 3`.
7. For a video you own or are authorized to redistribute, send
   `/leech https://vidara.to/<video-code>`.

The bot ignores messages from anyone other than `ADMIN_USER_ID` and ignores
group chats. It creates a random temporary file locally and deletes it after
the test. The Telethon session file and `.env` contain sensitive credentials;
keep them private.

The Vidara leech command accepts Vidara video page links (`/<code>`, `/e/<code>`
or `/v/<code>`), downloads the playable stream, and uploads it through MTProto.
Downloads are limited to 1900 MiB and temporary files are removed after the
upload attempt. The Vidara site may change its API or stream format; links that
require sign-in or other access the bot does not have are not supported. If the
stream separates audio and video, FFmpeg must be installed and available on
`PATH` for yt-dlp to combine them.

## Bot API endpoint

`BOT_API_BASE_URL` defaults to Telegram's hosted Bot API. To test against a
self-hosted Local Bot API Server, set it to that server's base URL, for example
`http://127.0.0.1:8081`. The Bot API and MTProto results are affected by server
location, network route, Telegram-side limits, and disk speed; this benchmark
does not guarantee a particular maximum speed.

MTProto uses Telethon's normal `send_file` behavior. This is a baseline
comparison, not a custom parallel-chunk uploader. If you want to test a tuned
parallel uploader later, benchmark it separately against these results.
