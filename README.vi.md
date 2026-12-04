# Telegram Local API for Hermes

[English](README.md) | [Tiếng Việt](README.vi.md)

Gói cấu hình và tích hợp Telegram Bot API Server cục bộ cho Hermes, cho phép gửi file lên tới **2 GB** qua localhost (cổng 8081). Gói này thay thế giới hạn 50 MB mặc định của Telegram Cloud và hoạt động cùng Hermes agent để gửi file dung lượng lớn trực tiếp từ máy chủ.

---

## 📦 Cấu trúc thư mục

```
.
├── README.md                       ← Tài liệu chính (Tiếng Anh)
├── README.vi.md                    ← Tài liệu Tiếng Việt (file này)
├── configure_telegram_bot_api.sh   ← Script cấu hình tương tác & quản lý service
├── telegram-bot-api.service        ← Systemd unit cho server
├── telegram-bot-api-server         ← Script khởi chạy (tự chọn binary / docker / proxy)
├── telegram_bot_proxy.py           ← Python local proxy (quản lý file cục bộ & fallback)
├── .env.example                    ← File mẫu biến môi trường (không commit thông tin mật)
├── CMakeLists.txt                  ← Cấu hình build CMake từ TDLib
├── build.html                      ← Hướng dẫn build từ mã nguồn gốc
├── LICENSE_1_0.txt                 ← Giấy phép Boost Software License
└── telegram-bot-api/               ← Mã nguồn TDLib telegram-bot-api gốc
```

---

## 🤖 Hướng dẫn dành cho AI Agent (Cài đặt tự động)

Nếu bạn dùng AI Agent (Hermes, Claude Code, Codex, Antigravity, Cursor, v.v.), chỉ cần copy và dán prompt mẫu dưới đây cho Agent tự đọc và cài đặt:

```text
Hãy clone repo https://github.com/Economiclawyer/Telegram-Local-API-for-Hermes.git, đọc README.md và cài đặt Telegram Local Bot API Server trên máy này để Hermes có thể gửi file > 50 MB (lên tới 2 GB).
- Copy telegram-bot-api-server và telegram_bot_proxy.py vào /usr/local/bin/ (chmod +x).
- Copy telegram-bot-api.service vào /etc/systemd/system/.
- Tạo /etc/telegram-bot-api/telegram-bot-api.env từ .env.example với quyền chmod 600 (KHÔNG hỏi TELEGRAM_API_ID hay TELEGRAM_API_HASH của tôi qua khung chat).
- Bật service telegram-bot-api qua systemd, sau đó hướng dẫn tôi tự điền TELEGRAM_API_ID và TELEGRAM_API_HASH trực tiếp vào /etc/telegram-bot-api/telegram-bot-api.env (hoặc chạy `sudo ./configure_telegram_bot_api.sh config`) rồi khởi động lại service.
```

---

## 🚀 Bắt đầu nhanh

### 1. Cấu hình server cục bộ

```bash
# Chạy script cấu hình tương tác (nhập API ID / Hash, cổng, v.v.)
sudo ./configure_telegram_bot_api.sh config
```

Script sẽ lưu cấu hình vào `/etc/telegram-bot-api/telegram-bot-api.env` với quyền `600`.

### 2. Khởi động / khởi động lại service

```bash
# Dùng script đi kèm
sudo ./configure_telegram_bot_api.sh restart

# Hoặc dùng systemctl
sudo systemctl restart telegram-bot-api
```

Kiểm tra server đang chạy:

```bash
curl -s http://127.0.0.1:8081/bot<YOUR_TOKEN>/getMe
# Kết quả mong đợi: {"ok":true,..."result":{...}}
```

### 3. Đăng xuất khỏi Telegram Cloud (bắt buộc trước khi dùng local mode)

```bash
sudo ./configure_telegram_bot_api.sh logout <YOUR_BOT_TOKEN>
```

### 4. Chế độ chạy (`RUN_MODE`)

Script khởi chạy mặc định dùng chế độ `auto`:

- **binary** – nếu đã cài sẵn binary `telegram-bot-api` và có API credentials.
- **docker** – chạy container `aiogram/telegram-bot-api:latest` (khuyên dùng nếu đã có API ID/Hash).
- **proxy** – chạy Python proxy chuyển tiếp tới `api.telegram.org` (lưu ý: muốn upload > 50 MB lên Telegram thực tế vẫn cần `binary` hoặc `docker` với TDLib Local Mode).

Bạn có thể ép chế độ chạy thông qua biến `RUN_MODE` trong file `.env`.

---

## 📡 Gửi file > 50 MB (lên tới 2 GB) từ Hermes

1. **Cài đặt local server** theo các bước trên.
2. **Cấu hình Hermes** trỏ endpoint Telegram tới `http://127.0.0.1:8081/bot<YOUR_TOKEN>` thay vì `https://api.telegram.org/bot<YOUR_TOKEN>`.
3. **Gửi file trực tiếp qua curl**:

```bash
curl -s -X POST "http://127.0.0.1:8081/bot<YOUR_TOKEN>/sendDocument" \
  -F "chat_id=YOUR_CHAT_ID" \
  -F "document=@/path/to/your/file.zip" \
  -F "caption=File from Hermes"
```

---

## ⚙️ Chi tiết biến cấu hình

| Biến                   | Mặc định       | Mô tả                                                        |
|------------------------|----------------|--------------------------------------------------------------|
| `TELEGRAM_API_ID`      | —              | Telegram API ID của bạn (lấy tại my.telegram.org/apps)       |
| `TELEGRAM_API_HASH`    | —              | Telegram API Hash của bạn                                    |
| `TELEGRAM_BOT_TOKEN`   | —              | Token bot tùy chọn, chỉ dùng cho lệnh kiểm tra `status`      |
| `TELEGRAM_HTTP_HOST`   | `127.0.0.1`    | Địa chỉ IP lắng nghe của proxy server                        |
| `TELEGRAM_HTTP_PORT`   | **8081**       | Cổng HTTP của local server                                   |
| `TELEGRAM_STAT_PORT`   | **8082**       | Cổng thống kê (tùy chọn)                                     |
| `TELEGRAM_DIR`         | `/var/lib/…`   | Thư mục lưu dữ liệu (state, file registry)                   |
| `TELEGRAM_TEMP_DIR`    | `/tmp/…`       | Thư mục tạm cho upload                                       |
| `TELEGRAM_LOCAL`       | **1**          | Bật chế độ local mode (upload tới 2 GB)                      |
| `MAX_FILE_SIZE`        | **2000M**      | Giới hạn kích thước upload của proxy (2 GB)                  |
| `RUN_MODE`             | `auto`         | Chọn `binary`, `docker`, `proxy`, hoặc `auto`                |
| `DOCKER_IMAGE`         | `aiogram/…:latest` | Docker image dùng khi `RUN_MODE=docker`                  |

---

## 📄 Giấy phép

- Mã nguồn gốc **telegram-bot-api** thuộc **Boost Software License** – xem `LICENSE_1_0.txt`.
- Các script và cấu hình đi kèm thuộc bản quyền © 2026 Economiclawyer, phát hành theo **MIT License**.
