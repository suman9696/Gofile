# 🚀 GoFile Telegram Downloader Bot

A Python Telegram bot that downloads **public GoFile files and folders** and sends each file to both the requesting user's PM and your configured `TARGET_CHAT_ID`.

## ✨ Features

- 📥 Single files + recursive public folders
- 🆓 Free-account guest-session access (no Premium API token required)
- 🔐 Password-protected links using `URL::password`
- 📊 Download progress and speed
- 📤 Delivery to requester PM + `TARGET_CHAT_ID`
- 🧹 Temporary files are removed after processing
- ⚙️ Configurable size, file-count and folder-depth limits

## ⚠️ GoFile access method

The GoFile downloader is adapted from the `gofile()` implementation in **SilentDemonSD/WZML-X**, specifically its `direct_link_generator.py`. It creates a temporary guest account token and computes the dynamic website token used by GoFile's website flow.

This is an **unofficial website-access method**, not a guaranteed stable GoFile API. GoFile can change its website token or restrict cloud-hosting IP addresses. Heroku may therefore fail even when the same link works from a local network. Public links only are supported; private or inaccessible content cannot be downloaded.

## 🔐 Heroku Config Vars

Required:

| Variable | Description |
|---|---|
| `BOT_TOKEN` | Telegram bot token from @BotFather |
| `TARGET_CHAT_ID` | Destination group/channel/user chat ID |

Optional:

| Variable | Default | Description |
|---|---:|---|
| `OWNER_ID` | `0` | Owner Telegram ID; enables `/stats` |
| `GOFILE_USER_AGENT` | Built-in Chrome UA | User-Agent used for GoFile website-token calculation |
| `GOFILE_WT_SALT` | `12af056dacea0b` | Fallback salt if GoFile's script cannot be read |
| `MAX_FILE_MB` | `48` | Maximum size per file |
| `MAX_FILES` | `50` | Maximum files in a folder |
| `MAX_DEPTH` | `8` | Maximum folder nesting |
| `STATUS_INTERVAL` | `2.5` | Progress update interval in seconds |

**You do not need `GOFILE_TOKEN` or a GoFile Premium account.**

The bot must be able to send documents to `TARGET_CHAT_ID`. Add it to the target group/channel and grant permission. For PM delivery, each requester must start the bot first.

## ☁️ Deploy on Heroku

1. Create a Heroku app and upload this project to GitHub.
2. Open **Heroku → Settings → Config Vars**.
3. Add `BOT_TOKEN` and `TARGET_CHAT_ID`. Add `OWNER_ID` if desired.
4. Deploy the repository.
5. In **Resources**, enable `worker:1`.
6. Check **More → View logs** for startup/errors.

### Heroku CLI

```bash
heroku login
heroku create YOUR-APP-NAME
heroku config:set BOT_TOKEN="YOUR_TELEGRAM_BOT_TOKEN"
heroku config:set TARGET_CHAT_ID="-1001234567890"
heroku config:set OWNER_ID="123456789"
git init
git add .
git commit -m "Deploy GoFile Telegram bot"
heroku git:remote -a YOUR-APP-NAME
git push heroku main
heroku ps:scale worker=1
heroku logs --tail
```

If your branch is `master`, use `git push heroku master`.

## 🤖 Commands

- `/start` or `/help` — instructions
- `/id` — show your Telegram user and chat IDs
- `/stats` — owner-only bot status

Send a link like `https://gofile.io/d/ABC123`.

For a password-protected link, send `https://gofile.io/d/ABC123::yourpassword`.

## 🧰 Troubleshooting

- **GoFile says not found/not public:** check that the link is valid and publicly accessible.
- **Works locally but not on Heroku:** GoFile may be restricting Heroku/cloud IPs.
- **Rate limited:** wait before retrying.
- **Target delivery fails:** check the target ID and bot permissions.
- **PM delivery fails:** the requester must open the bot and send `/start`.
- **File exceeds size limit:** adjust `MAX_FILE_MB` within Telegram's upload limits and your dyno's available disk.

## 📚 Source

- WZML-X: https://github.com/SilentDemonSD/WZML-X
- Adapted source: `bot/helper/mirror_leech_utils/download_utils/direct_link_generator.py` (`gofile()`)

This project reuses/adapts the GoFile downloader logic; it does not include the rest of WZML-X.
