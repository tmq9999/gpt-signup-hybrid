# Runbook — Vận hành Thanh toán UPI Ấn Độ (`v3.1.0`)

Hướng dẫn chuyên sâu về kiến trúc giao thức **Unified UPI AutoPay ₹0** (`upi_protocol.py`), cách vận hành trên **Web UI (`web/upi_runner.py`)**, công cụ dòng lệnh **`pay_upi_http.py`** và trình ghi vết **`record_pay_upi.py`**.

---

## 1. So sánh 3 Chế độ Thực thi UPI trong Dự án

| Thành phần | Mục đích sử dụng | Engine nền | Đặc điểm nổi bật |
|---|---|---|---|
| **Web UI — Tab `UPI QR`** (`web/upi_runner.py`) | **Vận hành chính thức hàng loạt** | `upi_protocol.py` + Warm Chromium Pool + SQLite | Kiểm tra nghiêm ngặt `amount == 0`, song song hoá Step `3b/4/5a`, giữ HTTP/2 theo sticky SID, tự động poll lên Plus và gửi/reply qua Telegram. |
| **`pay_upi_http.py`** | **Chạy CLI / kiểm thử tải nhiều chu kỳ (`--sub N`)** | `upi_protocol.py` (`curl_cffi`) | Phù hợp chạy tự động qua script dòng lệnh, xuất báo cáo JSON thống kê tỷ lệ `approved`. |
| **`record_pay_upi.py`** | **Nghiên cứu & Ghi vết HAR/Playwright Trace** | Login HTTP + Camoufox DOM | Lưu đầy đủ `trace.har`, `trace.zip`, `requests.jsonl` và ảnh chụp từng bước để đối chiếu giao thức. |

---

## 2. Đặc tả Pipeline UPI AutoPay ₹0 (`v3.1.0`)

```mermaid
flowchart LR
    S1["1. Login HTTP (anti409 + TOTP)"] --> S2["2. Create Checkout (promo, IN)"]
    S2 --> S3["3. Stripe Init (Kiểm tra amount == 0)"]
    S3 --> P["Song song: 3b Passive Verify + 4 Elements/Tax IN + 5a Token Config (0ms RAM)"]
    P --> S5b["5b. PM Create + Confirm (pm_id, AutoPay fam=1.00)"]
    S5b --> S5c["5c. Page Refresh"]
    S5c --> S6["6. ChatGPT Approve Loop (Phase Restart đổi SID + Billing IN nếu lỗi phiên)"]
    S6 --> S8["8. Verify Instructions Payload -> Xuất QR PNG + Poll Plus + Telegram"]
```

### Vì sao bắt buộc kiểm tra `amount == 0` và AutoPay Mandate (`fam=1.00`)?
- Khi tài khoản **đủ điều kiện dùng thử 1 tháng 0đ**, `payment_pages/{cs}/init` trả về `total == 0` paise kèm `SetupIntent` (hoặc `PaymentIntent` uỷ quyền định kỳ) có tham số `fam=1.00` (xác thực uỷ quyền ₹1 hoàn lại của mạng lưới UPI Ấn Độ) và hạn mức trần chu kỳ sau `199900` paise (`₹1,999.00`).
- Nếu tài khoản **không có ưu đãi 0đ**, Stripe trả thẳng `PaymentIntent` thu ngay `amount = 199900` paise. Khi `promo=true`, hệ thống **chặn ngay ở Step 3** để không tạo mã QR thu tiền thật ngoài ý muốn.

---

## 3. Quy tắc Cấu hình Proxy cho UPI Ấn Độ

1. **Loại IP bắt buộc:** Chỉ sử dụng **Residential** hoặc **Mobile** Ấn Độ (`country=IN`) hoặc dải NovProxy tương thích. Proxy Datacenter bị từ chối ở bước `confirm` hoặc `approve`.
2. **Phiên cố định (Sticky Session tối thiểu 5 phút):**
   - Toàn bộ chuỗi bước từ `2=checkout` đến `6=approve` phải giữ nguyên cùng một địa chỉ IP để khớp phiên giữa OpenAI và Stripe.
   - Với **NovProxy** (`*.novproxy.io`), `web/upi_runner.py` tự động chuyển `socks5:443` sang `http:1000`, gắn `-sid-<8hex>-t-5` và bật **HTTP/2 Keep-Alive** cho toàn bộ phiên đó.
3. **Chính sách `proxy_from_step`:**
   - Trên Web UI mặc định `upi.proxy_from_step = 2` (`1=login` đi trực tiếp tốc độ cao, `2..6` đi qua sticky proxy).
   - Nếu muốn đồng nhất IP ngay từ bước đăng nhập OAuth, đổi `upi.proxy_from_step = 1`.

---

## 4. Hướng dẫn chạy CLI: `pay_upi_http.py` & `record_pay_upi.py`

### 4.1 Chạy `pay_upi_http.py` (Thuần HTTP qua CLI)

```powershell
.\.venv\Scripts\python.exe -u -m gpt_signup_hybrid.pay_upi_http `
  --combo "email@example.com|Password123!|BASE32_TOTP_SECRET" `
  --vpa "dpmgpt123@okhdfcbank" `
  --proxy "http://user-sid-a1b2c3d4-t-5:pass@us.novproxy.io:1000" `
  --proxy-from-step 2 `
  --sub 10 `
  --output runtime\upi_cli_result.json
```

Các cờ hữu ích:
- `--sub N`: Số lượt thử xác nhận liên tiếp trên phiên.
- `--sub-rotate-billing`: Đổi ngẫu nhiên thông tin địa chỉ bang/thành phố Ấn Độ mỗi lượt.
- `--retry-attempts 3 --retry-backoff 1.5`: Tự động thử lại khi proxy timeout mạng tạm thời.

### 4.2 Chạy `record_pay_upi.py` (Ghi HAR & Trace với trình duyệt)

```powershell
.\.venv\Scripts\python.exe -u -m gpt_signup_hybrid.record_pay_upi `
  --combo "email@example.com|Password123!|BASE32_TOTP_SECRET" `
  --vpa "test@okhdfcbank" `
  --proxy "http://user-sid-a1b2c3d4-t-5:pass@us.novproxy.io:1000" `
  --no-auto-submit
```

Dữ liệu ghi vết được xuất đầy đủ tại `runtime/research_logs/pay_upi_<timestamp>_<email>/` (`trace.har`, `trace.zip`, `actions.jsonl`, `requests.jsonl`, `screenshots/`).

---

## 5. Xử lý các tình huống thường gặp (Troubleshooting)

| Hiện tượng | Nguyên nhân gốc | Cách xử lý |
|---|---|---|
| **`no free offer` / `amount=199900`** | Tài khoản không có khuyến mãi dùng thử ₹0 tại vùng thanh toán hiện tại. | Chỉ đưa các tài khoản có badge `TRIAL 0Đ` / `UPI` vào tab UPI QR (hoặc tắt `promo` nếu chủ động muốn thanh toán gói trả phí đầy đủ). |
| **`Phase Restart 1/2` trong log** | Phiên checkout gặp lỗi backend tạm thời hoặc exit IP hiện tại không ổn định ở bước `approve`. | Cơ chế tự động: hệ thống tự xoay sang `-sid-` mới + hồ sơ địa chỉ Ấn Độ mới và tạo lại phiên sạch mà không cần can thiệp tay. |
| **Khách quét QR sau phút thứ 5 vẫn báo Plus chuẩn xác** | Sticky proxy `-t-5` hết hạn sau 5 phút trong khi mã QR có hạn ~7 phút. | Đã xử lý tự động trong `v3.1.0`: `UpiJobManager.check_plan()` tự động fallback sang kết nối trực tiếp (`proxy=None`) nếu proxy cũ hết TTL. |
| **Telegram không gửi tin nhắn** | Chưa bật hoặc điền thiếu `Bot Token` / `Chat ID`. | Mở **Settings → Telegram**, điền thông tin, bật công tắc kích hoạt và bấm **Test** để xác nhận. |
