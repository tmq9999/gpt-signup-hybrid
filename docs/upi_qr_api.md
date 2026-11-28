# UPI QR API Reference (`v3.1.0`)

Tài liệu này mô tả đầy đủ hai giao diện API phục vụ phân hệ **UPI AutoPay ₹0 QR**:
1. **Web Server API chính (`/api/upi/*` trên cổng `8083`)** — hỗ trợ hàng đợi bất đồng bộ, lưu trữ SQLite bền vững, SSE realtime, tự động kiểm tra nâng cấp Plus và thông báo Telegram 2 giai đoạn.
2. **Standalone Loopback Server (`test/upi_qr_api_server.py` trên cổng `8091`)** — endpoint đồng bộ trả trực tiếp ảnh PNG cho script tích hợp nội bộ.

---

## Phần 1 — Web Server API chính (`/api/upi/*`)

Tất cả các endpoint dưới đây yêu cầu header `X-API-Token: <token>` (hoặc query `?token=<token>` khi kết nối SSE / tải ảnh).

### 1. Đọc & Cập nhật cấu hình UPI (`Settings Store`)

- **`GET /api/upi/config`** — Trả về cấu hình UPI hiện hành từ bảng `settings`:
  ```json
  {
    "promo": true,
    "confirm_mode": "pm_id",
    "approve_retries": 8,
    "approve_delay": 3.0,
    "approve_proxy_batch": 10,
    "proxy_from_step": 2,
    "max_phase_restarts": 2,
    "verify_instructions": true,
    "local_mandate_enabled": true,
    "browser_approve_fallback": true,
    "passive_captcha_enabled": true,
    "max_concurrent": 2
  }
  ```
- **`PUT /api/upi/config`** — Cập nhật write-through các khóa `upi.*` vào SQLite.

### 2. Tạo Job lấy mã QR UPI

- **`POST /api/upi/jobs`**
  ```json
  {
    "combos": [
      "user1@gmail.com|Password123!|JBSWY3DPEBLW64TMMQ======"
    ],
    "promo": true
  }
  ```
  - Mỗi job được ghi bền vững vào bảng `jobs` (`job_type = "upi"`) và `job_logs`.
  - Khi `promo: true`, pipeline kiểm tra bắt buộc `amount == 0` paise; nếu tài khoản không có ưu đãi ₹0 (trả về `199900` paise), job dừng sớm với lỗi rõ ràng.

### 3. Truy vấn danh sách Job, Ảnh QR & Luồng SSE

- **`GET /api/upi/jobs`** — Trả về danh sách toàn bộ job UPI (bao gồm cả các job được khôi phục từ SQLite sau khi khởi động lại server, kèm `qr_expires_at`, `payment_link`, `is_plus`, `tg_sent`, `tg_message_id`).
- **`GET /api/upi/jobs/{job_id}/qr`** — Trả về file ảnh `image/png` đã gắn nhãn email tại `runtime/upi_qr/{job_id}.png`.
- **`GET /api/upi/stream?token=<token>`** — Kênh Server-Sent Events (`text/event-stream`) phát sự kiện `snapshot`, `job_update`, `log` theo thời gian thực.

### 4. Kiểm tra nâng cấp ChatGPT Plus (`check_plan`)

- **`POST /api/upi/jobs/{job_id}/check_plan`**
  - Ưu tiên dùng `accessToken` mới nhất từ `/api/auth/session` trước khi gọi `accounts/check`.
  - Nếu sticky proxy 5 phút đã hết hạn gây lỗi kết nối, tự động thử lại trực tiếp (`proxy=None`) để không bỏ sót tài khoản đã thanh toán.
  - Ngoài việc gọi thủ công, `UpiJobManager` tự động chạy nền `_auto_poll_plan_until_plus(job_id)` mỗi `15s` trong suốt thời gian mã QR còn hạn và thêm `120s` sau khi hết hạn.
  - Ngay khi phát hiện `is_plus: true` lần đầu tiên, hệ thống lưu vào `_plus_cache` + SQLite và tự động gọi `TelegramNotifier.notify_upi_plus_upgraded()` để **reply vào tin nhắn ảnh QR gốc trên Telegram** kèm `<tg-spoiler><pre>email|password|secret</pre></tg-spoiler>`.

### 5. Gửi / Gửi lại QR sang Telegram

- **`GET /api/upi/telegram`** / **`PUT /api/upi/telegram`** — Đọc/lưu `bot_token`, `chat_id`, `topic_id`, `enabled`.
- **`POST /api/upi/telegram/test`** — Kiểm tra kết nối tới Telegram Bot API.
- **`POST /api/upi/jobs/{job_id}/notify`** — Chủ động gửi lại (`force=True`) ảnh QR PNG (nhận diện PNG/SVG qua magic bytes) kèm `payment_link` sang Telegram và cập nhật `tg_message_id` mới.

---

## Phần 2 — Standalone Loopback API (`test/upi_qr_api_server.py`)

Dành cho kịch bản gọi HTTP đồng bộ từ script nội bộ trên `127.0.0.1` mà không cần mở Web UI:

### Khởi chạy Server

```powershell
.\.venv\Scripts\python.exe test\upi_qr_api_server.py --host 127.0.0.1 --port 8091
```

Kiểm tra trạng thái:
```powershell
Invoke-RestMethod http://127.0.0.1:8091/health
# {"ok": true}
```

### Gửi yêu cầu lấy ảnh PNG trực tiếp (`POST /upi-qr`)

```powershell
$body = @{
  account_line = 'email@example.com|Password123!|BASE32_TOTP_SECRET'
  promo = $true
} | ConvertTo-Json

Invoke-WebRequest `
  -Uri 'http://127.0.0.1:8091/upi-qr' `
  -Method POST `
  -ContentType 'application/json' `
  -Body $body `
  -OutFile 'runtime\upi_qr\manual_qr.png'
```

- **`200 OK` (`Content-Type: image/png`):** Trả trực tiếp nội dung ảnh QR kèm các header `X-UPI-QR-Account`, `X-UPI-QR-Amount`, `X-UPI-QR-Approve`, `X-UPI-QR-Source-Url`.
- **`409 Conflict`:** Tài khoản không đủ điều kiện ưu đãi ₹0 (`amount != 0` khi `promo=true`).
- **`502 Bad Gateway` / `504 Gateway Timeout`:** Lỗi upstream hoặc hết thời gian chờ.
