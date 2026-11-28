# Project Overview & Product Development Requirements (v3.1.0)

## Executive Summary

**gpt_signup_hybrid (GSH v3.1.0)** là hệ thống tự động hoá khép kín vòng đời tài khoản ChatGPT theo kiến trúc **Hybrid Python 3.13 + Safe Rust Core**:
**đăng ký hàng loạt → thực thi Sentinel VM in-process (`sentinel_vm.dll`) → bật 2FA (TOTP) → tự động kiểm tra Coupon & phương thức thanh toán 0đ (Badge UI) → sinh mã QR UPI AutoPay ₹0 Trial → theo dõi quét QR realtime & báo nâng cấp Plus qua Telegram**, vận hành qua Web UI cục bộ (`FastAPI`, cổng `8083`), CLI, Docker Desktop hoặc file độc lập `GSH.exe` trên Windows.

**Version:** `3.1.0` · **Runtime:** Python `3.13` + Rust `1.97+` (`abi3-py39` PyO3 + `sentinel_vm.dll`) · **DB:** SQLite WAL · **Container:** Docker Multi-Stage (`gpt-signup-hybrid:latest`)

---

## Danh mục tính năng cốt lõi (v3.1.0)

| Tính năng | Trạng thái | Chi tiết triển khai |
|---|---|---|
| **Đăng ký hàng loạt đa chế độ** | ✅ Hoàn tất | Hỗ trợ **Camoufox**, **Multilogin Quick Profile (CDP)** và **Pure Request (`curl_cffi` `chrome146`)**; tối đa `1–200` worker song song. |
| **Luồng đăng ký chuẩn hoá** | ✅ Hoàn tất | `email → create password → otp email → about you → callback → get session → enable 2FA → check coupon → Done`. Xử lý trang trung gian `/choose-an-account` và poll sẵn sàng `accessToken`. |
| **Sentinel 3-Tier Engine** | ✅ Hoàn tất | Tầng 1: `sentinel_vm.dll` Rust FFI in-process (`~1–3 ms`, giải PoW + Turnstile VM + `_so` từ 1 lần `/sentinel/req`). Tầng 2: Node.js VM (`openai_sentinel_quickjs.js`). Tầng 3: `sentinel-pow-rs` (`5.2x`). |
| **Unified UPI AutoPay ₹0 Engine** | ✅ Hoàn tất | `upi_protocol.py` hỗ trợ đủ `cpmt_*` / `oaics_*` / `cs_*`, kiểm tra nghiêm ngặt `amount == 0`, tạo `pm_id` + AutoPay Mandate (`fam=1.00`), song song hoá Step `3b/4/5a`, cache RAM `StripeTokenConfig` 30 phút, Warm Chromium Pool và HTTP/2 Keep-Alive theo sticky SID. |
| **Polling Quét QR & Telegram 2-Stage** | ✅ Hoàn tất | Theo dõi nâng cấp Plus trực tiếp khi QR đang sống + 120s sau hết hạn (`_auto_poll_plan_until_plus`), lưu SQLite `job_type='upi'` bền vững qua restart và tự động reply vào tin nhắn QR trên Telegram kèm `<tg-spoiler>email\|pass\|secret</tg-spoiler>`. |
| **Kiểm tra Coupon & Badge UI** | ✅ Hoàn tất | Probe read-only sau khi đăng ký / lấy session (`plus-1-month-free`, `team-1-month-free`, Stripe `payment_pages/{cs}/init`); hiển thị nhãn `TRIAL 0Đ`, `MOMO TRIAL 0Đ`, `APPLE PAY`, `GPAY`, `CARD`, `LINK`, `GOPAY`, `PAYPAL`, `UPI`, `TEAM TRIAL` và lọc copy theo nhóm. |
| **Lõi tăng tốc Rust PyO3 (10 crate)** | ✅ Hoàn tất | 31 hàm chuyển sang Safe Rust (`#![forbid(unsafe_code)]`), đạt `6.442/6.442` recorded cases và `10/10 gate` PASS (tăng tốc `1.5x – 7.6x`). |
| **5+ Mail Providers & Gmail94** | ✅ Hoàn tất | Outlook Cascade (DongVanFB → MS Graph), Gmail94 (tuỳ chọn mua mail + preflight số dư), Cloudflare Worker, Gmail Advanced. |
| **Docker Desktop & Windows `GSH.exe`** | ✅ Hoàn tất | Multi-stage `Dockerfile` tích hợp sẵn Node.js + Xvfb + Chromium + Firefox + Camoufox; `scripts/build_exe.py` đóng gói standalone `GSH.exe`. |

---

## Yêu cầu chức năng (Functional Requirements)

1. **Chuỗi bước đăng ký chính xác & đồng nhất giao thức mạng**
   - Đồng bộ `User-Agent`, `sec-ch-ua` GREASE brand và `navigator` profile theo đúng TLS profile token (`chrome146`, `chrome145`, `firefox135`...) qua `user-agent-profile-rs`.
   - Mỗi bước nhạy cảm chỉ gọi `/backend-api/sentinel/req` đúng 1 lần để giữ mã challenge `c` nhất quán giữa `Openai-Sentinel-Token` và `Openai-Sentinel-So-Token`.

2. **Thanh toán UPI AutoPay ₹0 Trial chính xác & tốc độ cao**
   - Xác minh bắt buộc `total == 0` paise khi bật `promo=true`; từ chối ngay nếu phiên trả về `199900` paise để không xuất QR thu phí sai.
   - Tự động chuẩn hoá proxy NovProxy sang HTTP cổng `1000` kèm phiên cố định `-sid-<8hex>-t-5`, giữ kết nối HTTP/2 Keep-Alive suốt phiên và xoay mới cả SID + hồ sơ thanh toán Ấn Độ khi Phase Restart.
   - Tự động phát hiện tài khoản lên gói Plus khi người dùng quét mã QR (kể cả khi sticky proxy 5 phút đã hết hạn nhờ cơ chế fallback kết nối trực tiếp khi kiểm tra gói) và gửi thông báo phản hồi trên Telegram.

3. **Kiểm tra Coupon & Phương thức thanh toán 0đ (`coupon_check.py`)**
   - Thực thi tự động ở chế độ read-only sau khi có `access_token` hợp lệ trên cả luồng **Reg** và **Get Session**.
   - Xác định trạng thái `eligible` chưa `redeemed`, kiểm tra `amount_due == 0` trên phiên khởi tạo Stripe và chuyển thành danh sách badge qua `coupon-check-rs`.

4. **Quản trị cấu hình tập trung & Bền vững dữ liệu (SQLite WAL)**
   - Bảng `settings` trong `runtime/data.db` là nguồn dữ liệu duy nhất cho mọi cấu hình runtime.
   - Toàn bộ các loại job (`signup`, `session`, `upi`, `link`), log tiến trình và `_plus_cache` được lưu vào SQLite và khôi phục tự động khi khởi động lại tiến trình hoặc Docker container.

---

## Yêu cầu phi chức năng (Non-Functional Requirements)

| Hạng mục | Chỉ tiêu đạt được (v3.1.0) | Ghi chú kỹ thuật |
|---|---|---|
| **Độ trễ giải Sentinel** | **`1–3 ms`** (`sentinel_vm.dll`) | Giảm ~100x so với khởi tạo tiến trình rời mỗi lần gọi. |
| **Tốc độ pipeline UPI QR** | **Giảm `25–45 s`/job** | Nhờ `asyncio.gather` Step `3b/4/5a`, `StripeTokenConfig` RAM cache (`0ms`), Warm Chromium Pool và Sticky HTTP/2 Keep-Alive. |
| **Tốc độ lõi tính toán** | **Nhanh hơn `1.5x – 7.6x`** | 10 crate PyO3 Safe Rust (`solve_pow` 7.6x, `compute_js_checksum` 6.6x). |
| **An toàn bộ nhớ Rust** | **100% Safe Rust trên PyO3** | `#![forbid(unsafe_code)]` trên cả 10 crate; kiểm định bằng `rust-anything gate`. |
| **Khôi phục sau sự cố** | **100% job & QR còn hạn** | Khôi phục từ SQLite WAL (`jobs`, `job_logs`, `session_results`) ngay khi khởi động server. |
| **Bảo mật API nội bộ** | **100% route `/api/*` có xác thực** | Loopback auto-token; Docker/LAN yêu cầu `GPT_SIGNUP_WEB_TOKEN`. |

---

## Dữ liệu đầu ra

| Đường dẫn | Định dạng | Thời điểm ghi |
|---|---|---|
| `runtime/data.db` | SQLite WAL | Liên tục trong suốt vòng đời job (`signup`, `session`, `upi`, `link`), combo, session, coupon badges và settings. |
| `runtime/sessions/signup-<ts>-<email>.json` | JSON đầy đủ (`SignupResult` + `coupon_info`) | Ngay sau khi đăng ký hoàn tất. |
| `runtime/sessions/accounts.txt` | `email\|password\|2fa_secret` | Sau khi kích hoạt 2FA thành công. |
| `runtime/sessions/links.txt` | URL thanh toán (`pay.openai.com` / GoPay) | Sau khi job Get Link hoàn tất. |
| `runtime/upi_qr/<id>.png` | Ảnh PNG mã QR thanh toán có nhãn tài khoản | Sau khi tạo mã QR UPI AutoPay thành công. |
