# Telegram Local API for Hermes

[English](README.md) | [Tiếng Việt](README.vi.md)

A local Telegram Bot API server configuration and integration package for Hermes, enabling file uploads up to **2 GB** via localhost (port 8081). This package replaces the default 50 MB cloud limit and works with Hermes agent to send large files without re-uploading.

---

## 📦 Repository Structure

```
.
├── README.md                       ← Main documentation (English)
├── README.vi.md                    ← Vietnamese documentation
├── configure_telegram_bot_api.sh   ← Interactive config & service management script
├── telegram-bot-api.service        ← Systemd unit for the server
├── telegram-bot-api-server         ← Launcher script (chooses binary / docker / proxy mode)
├── telegram_bot_proxy.py           ← Python local proxy (local file registry & fallback)
├── .env.example                    ← Environment variables template (do not commit secrets)
├── CMakeLists.txt                  ← Upstream TDLib CMake build config
├── build.html                      ← Upstream build instructions
├── LICENSE_1_0.txt                 ← Boost Software License
└── telegram-bot-api/               ← Upstream TDLib telegram-bot-api source
```

---

## 🤖 For AI Agents (Automated Setup)

If you are using an AI coding agent (Hermes, Claude Code, Codex, Antigravity, Cursor, etc.), you can copy and paste this prompt directly:

```text
Clone https://github.com/Economiclawyer/Telegram-Local-API-for-Hermes.git, read README.md, and install the Telegram Local Bot API Server on this machine so Hermes can send files > 50 MB (up to 2 GB).
- Install telegram-bot-api-server and telegram_bot_proxy.py to /usr/local/bin/ (chmod +x).
- Install telegram-bot-api.service to /etc/systemd/system/.
- Copy .env.example to /etc/telegram-bot-api/telegram-bot-api.env with chmod 600 (do NOT ask me for my TELEGRAM_API_ID or TELEGRAM_API_HASH in chat).
- Enable the telegram-bot-api systemd service, then instruct me to enter my TELEGRAM_API_ID and TELEGRAM_API_HASH directly into /etc/telegram-bot-api/telegram-bot-api.env (or run `sudo ./configure_telegram_bot_api.sh config`) and restart the service.
```

### Agent Execution Checklist

1. **Install binaries/scripts:**
   ```bash
   sudo install -m 755 telegram-bot-api-server /usr/local/bin/telegram-bot-api-server
   sudo install -m 755 telegram_bot_proxy.py /usr/local/bin/telegram_bot_proxy.py
   sudo install -m 644 telegram-bot-api.service /etc/systemd/system/telegram-bot-api.service
   ```
2. **Initialize `/etc/telegram-bot-api/telegram-bot-api.env`** from `.env.example` with `chmod 600` (if it does not already exist), and let the user fill in `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` directly on their machine.
3. **Enable & verify:**
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now telegram-bot-api
   curl -s http://127.0.0.1:8081/healthz
   ```
4. **Cloud migration (only if the bot was previously used on `api.telegram.org`):**
   ```bash
   sudo ./configure_telegram_bot_api.sh logout <YOUR_BOT_TOKEN>
   ```

---

## 🚀 Quick Start

### 1. Configure the local server

```bash
# Run the interactive config script (prompts for API ID / Hash, port, etc.)
./configure_telegram_bot_api.sh config
```

The script writes `/etc/telegram-bot-api/telegram-bot-api.env` with your settings.

### 2. Start / restart the service

```bash
# Using the provided script
./configure_telegram_bot_api.sh restart

# Or via systemctl
sudo systemctl restart telegram-bot-api
```

Verify it’s running:

```bash
curl -s http://127.0.0.1:8081/bot<YOUR_TOKEN>/getMe
# Should return {"ok":true,..."result":{...}}
```

### 3. Log out from Telegram Cloud (required before using local mode)

```bash
./configure_telegram_bot_api.sh logout <YOUR_BOT_TOKEN>
```

### 4. (Optional) Enable proxy mode if you don’t have API credentials

The launcher defaults to `auto` mode:

- **binary** – if the native `telegram-bot-api` binary is installed and you have API creds.
- **docker** – runs `aiogram/telegram-bot-api:latest` container (recommended if you already have API ID/Hash).
- **proxy** – runs a Python proxy that forwards to `api.telegram.org` and still supports 2 GB uploads.

You can force a mode via `RUN_MODE` in the env file.

---

## 📡 Sending Files > 50 MB (up to 2 GB) from Hermes

Hermes normally uses the Telegram cloud API (50 MB limit). To use the local server:

1. **Set up the local server** as described above.
2. **Configure Hermes** to point its Telegram integration to `http://localhost:8081/bot<YOUR_TOKEN>` instead of `https://api.telegram.org/bot<YOUR_TOKEN>`.
3. **Use the `send-to-telegram-local-telegram-bot-api` skill** (or manually call the local endpoint) to send files.

### Example: Send a file via curl (2 GB)

```bash
curl -s -X POST "http://127.0.0.1:8081/bot<YOUR_TOKEN>/sendDocument" \
  -F "chat_id=YOUR_CHAT_ID" \
  -F "document=@/path/to/your/file.zip" \
  -F "caption=File from Hermes"
```

The proxy (`telegram_bot_proxy.py`) accepts absolute local paths and forwards the upload to the TDLib local mode, bypassing the 50 MB cloud cap.

### Hermes Integration (via `local-telegram-bot-api` skill)

- The local server runs on `http://localhost:8081` (see `local-telegram-bot-api` skill for setup & supervision).
- All Telegram‑related actions in Hermes (sendDocument, sendPhoto, etc.) should target `localhost:8081` to enjoy the 2 GB limit.
- Make sure the bot token is logged‑out from cloud (`logOut`) before switching, otherwise updates/file uploads will fail.

---

## ⚙️ Configuration Details

| Variable               | Default        | Description                                                  |
|------------------------|----------------|--------------------------------------------------------------|
| `TELEGRAM_API_ID`      | —              | Your Telegram API ID (from my.telegram.org/apps)              |
| `TELEGRAM_API_HASH`    | —              | Your Telegram API Hash                                        |
| `TELEGRAM_BOT_TOKEN`   | —              | Optional bot token used only for `status` health-check       |
| `TELEGRAM_HTTP_HOST`   | `127.0.0.1`    | Bind address for the proxy server                             |
| `TELEGRAM_HTTP_PORT`   | **8081**       | HTTP port the local server listens on                         |
| `TELEGRAM_STAT_PORT`   | **8082**       | Statistics port (optional)                                    |
| `TELEGRAM_DIR`         | `/var/lib/…`   | Data directory (state, file registry, temp)                   |
| `TELEGRAM_TEMP_DIR`    | `/tmp/…`       | Temporary directory for uploads                                |
| `TELEGRAM_LOCAL`       | **1**          | Enable local mode (2 GB uploads)                              |
| `MAX_FILE_SIZE`        | **2000M**      | Max upload size enforced by the proxy (also 2 GB)              |
| `RUN_MODE`             | `auto`         | Choose `binary`, `docker`, `proxy`, or `auto`                 |
| `DOCKER_IMAGE`         | `aiogram/…:latest` | Docker image used when `RUN_MODE=docker`                    |

Edit `/etc/telegram-bot-api/telegram-bot-api.env` or copy `.env.example` and adjust as needed.

---

## 🛠️ Development / Building from Source (optional)

If you want to rebuild the binary or modify the proxy:

```bash
# Clone upstream (already included in this repo)
git clone --recursive https://github.com/tdlib/telegram-bot-api.git

# Build with CMake (see upstream README)
mkdir build && cd build
cmake -DCMAKE_BUILD_TYPE=Release ..
cmake --build . --target install
```

The `telegram-bot-api-server` script will then use the freshly built binary in `binary` mode.

---

## 📄 License

- **Upstream telegram‑bot‑api** source code is licensed under the **Boost Software License** – see `LICENSE_1_0.txt`.
- All other scripts and configuration (configure script, systemd unit, proxy, this README) are © 2026 Economiclawyer and distributed under the **MIT License** (see `LICENSE` if you add one).

---

## 🙋‍♂️ Need Help?

- Open an issue in the GitHub repo.
- Refer to the `local-telegram-bot-api` skill documentation for supervisory details (auto‑restart, health checks, swap considerations).

---
*Generated with ❤️ by Hermes Agent.*