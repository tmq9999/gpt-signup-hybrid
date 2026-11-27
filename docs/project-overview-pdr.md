# Project Overview & Product Development Requirements (v3.0.0)

## Executive Summary

**gpt_signup_hybrid (GSH v3.0.0)** là hệ thống tự động hoá khép kín vòng đời tài khoản ChatGPT với kiến trúc **Hybrid Python + Safe Rust Core**:
**đăng ký hàng loạt → giải Sentinel in-process (`sentinel_vm.dll`) → bật 2FA (TOTP) → tự động kiểm tra Coupon & phương thức thanh toán 0đ (Badge UI) → lấy Session / QR thanh toán**, vận hành qua Web UI cục bộ (`FastAPI`, cổng `8083`) hoặc CLI, đóng gói độc lập thành `GSH.exe` trên Windows.

**Version:** 3.0.0 · **Runtime:** Python 3.13 + Rust 1.97+ (`abi3-py39` PyO3 + `sentinel_vm.dll`) · **DB:** SQLite WAL · **Stack:** Camoufox + Multilogin CDP + `curl_cffi` (`chrome146`) + FastAPI

---

## Danh mục tính năng cốt lõi (v3.0.0)

| Tính năng | Trạng thái | Chi tiết triển khai |
|---|---|---|
| **Đăng ký hàng loạt đa chế độ** | ✅ Hoàn tất | Hỗ trợ **Camoufox**, **Multilogin Quick Profile (CDP)** và **Pure Request (`curl_cffi` `chrome146`)**; tối đa 1–200 worker song song. |
| **Luồng đăng ký chuẩn hoá** | ✅ Hoàn tất | `email → create password → otp email → about you → callback → get session → enable 2FA → check coupon → Done`. Xử lý trang trung gian `/choose-an-account` và poll sẵn sàng `accessToken`. |
| **Sentinel 3-Tier Engine** | ✅ Hoàn tất | Tầng 1: `sentinel_vm.dll` Rust FFI in-process (~1–3ms, giải PoW + Turnstile VM + `_so` từ 1 lần `/sentinel/req`). Tầng 2: Node QuickJS (`sdk.js` `20260810913b`). Tầng 3: `sentinel-pow-rs` (5.2x). |
| **Kiểm tra Coupon & Badge UI** | ✅ Hoàn tất | Probe read-only sau khi đăng ký / lấy session (`plus-1-month-free`, `team-1-month-free`, Stripe `payment_pages/{cs}/init`); hiển thị nhãn `TRIAL 0Đ`, `MOMO TRIAL 0Đ`, `APPLE PAY`, `GPAY`, `CARD`, `LINK`, `GOPAY`, `PAYPAL`, `UPI`, `TEAM TRIAL` và lọc copy theo nhóm. |
| **Lõi tăng tốc Rust PyO3 (10 crate)** | ✅ Hoàn tất | 31 hàm chuyển sang Safe Rust (`#![forbid(unsafe_code)]`), đạt `6.442/6.442` recorded cases và `10/10 gate` PASS (tăng tốc 1.9x – 7.6x). |
| **Bật 2FA TOTP fail-safe** | ✅ Hoàn tất | Lưu secret ngay sau bước enroll (`on_enroll`), hỗ trợ kích hoạt idempotent, xuất `runtime/sessions/accounts.txt`. |
| **5+ Mail Providers & Gmail94** | ✅ Hoàn tất | Outlook Cascade (DongVanFB → MS Graph), Gmail94 (mua mail + preflight số dư), Cloudflare Worker, Gmail Advanced. |
| **UPI QR & Payment Link** | ✅ Hoàn tất | Giải mã `js_checksum`/`rv_timestamp` (`stripe-token-rs`), tạo QR UPI PNG và trích xuất link `pay.openai.com` / GoPay Midtrans (`payment-link-rs`). |
| **iCloud HME & AutoReg** | ✅ Hoàn tất | Vòng lặp sinh/quản lý Hide My Email và tự động đẩy sang pipeline đăng ký. |
| **Đóng gói Windows `GSH.exe`** | ✅ Hoàn tất | Tích hợp sẵn `sentinel_vm.dll`, 10 gói PyO3, static UI, Chromium (tuỳ chọn) và cơ chế chống tua giờ `_expire_check.py`. |

---

## Yêu cầu chức năng (Functional Requirements)

1. **Chuỗi bước đăng ký chính xác & sạch dấu vết mạng**
   - Đồng bộ `User-Agent`, `sec-ch-ua` GREASE brand và `navigator` profile theo đúng TLS impersonation token (`chrome146`, `chrome145`, `firefox135`...) qua `user-agent-profile-rs`.
   - Không rò rỉ header nội bộ (`oai-device-id`, high-entropy client hints) sang các endpoint không yêu cầu trên `auth.openai.com`.
   - Mỗi bước nhạy cảm chỉ gọi `/backend-api/sentinel/req` đúng 1 lần để giữ mã challenge `c` nhất quán giữa `Openai-Sentinel-Token` và `Openai-Sentinel-So-Token`.

2. **Kiểm tra Coupon & Phương thức thanh toán 0đ (`coupon_check.py`)**
   - Thực thi tự động ở chế độ read-only sau khi có `access_token` hợp lệ (trên cả luồng **Reg** và **Get Session**).
   - Xác định chính xác trạng thái `eligible` chưa `redeemed`, kiểm tra `amount_due == 0` trên phiên khởi tạo Stripe theo quốc gia của IP/region và chuyển thành danh sách mã badge chuẩn qua `coupon-check-rs`.
   - Giao diện hiển thị badge màu trực quan giống thiết kế chuẩn, kèm bộ đếm thống kê (`Trial 0đ`, `MoMo`, `Card`, `Free`) và nút Copy lọc theo loại.

3. **Quản trị cấu hình tập trung (SQLite Settings Store)**
   - Bảng `settings` trong `runtime/data.db` là nguồn dữ liệu duy nhất cho cấu hình runtime.
   - Mọi thay đổi từ UI được ghi write-through vào SQLite và áp dụng ngay cho các JobManager đang chạy.

4. **Khôi phục trạng thái & Bền vững dữ liệu**
   - SQLite chế độ WAL tự động chạy migration khi khởi động.
   - Refresh token của Outlook được lưu xuống DB trước khi cập nhật bộ nhớ (persist-before-mutate).
   - Các job dở dang khi tiến trình dừng đột ngột được phục hồi trạng thái an toàn khi mở lại.

---

## Yêu cầu phi chức năng (Non-Functional Requirements)

| Hạng mục | Chỉ tiêu đạt được (v3.0.0) | Ghi chú kỹ thuật |
|---|---|---|
| **Độ trễ giải Sentinel** | **1–3 ms** (`sentinel_vm.dll`) | Giảm ~100x so với spawn tiến trình Node.js rời (~200–400ms). |
| **Tốc độ lõi tính toán** | **Nhanh hơn 1.9x – 7.6x** | 10 crate PyO3 Safe Rust (`solve_pow` 7.6x, `compute_js_checksum` 6.6x, `sanitize_proxy_text` 6.6x). |
| **An toàn bộ nhớ Rust** | **100% Safe Rust trên PyO3** | `#![forbid(unsafe_code)]` trên cả 10 crate; kiểm định tự động bằng `rust-anything gate`. |
| **Tương thích ngược** | **Fallback 100% không gián đoạn** | Tự động dùng hàm Python gốc nếu môi trường thiếu `.pyd` hoặc `sentinel_vm.dll`. |
| **Độ trễ cập nhật UI** | **< 200 ms** | Đẩy sự kiện trực tiếp qua `/api/sse` đa kênh. |
| **Bảo mật API nội bộ** | **100% route `/api/*` có xác thực** | Loopback auto-token; mở LAN bắt buộc `--unsafe-expose-network`. |

---

## Dữ liệu đầu ra

| Đường dẫn | Định dạng | Thời điểm ghi |
|---|---|---|
| `runtime/data.db` | SQLite WAL | Liên tục trong suốt vòng đời job, combo, session, coupon badges và settings. |
| `runtime/sessions/signup-<ts>-<email>.json` | JSON đầy đủ (`SignupResult` + `coupon_info`) | Ngay sau khi đăng ký hoàn tất. |
| `runtime/sessions/accounts.txt` | `email\|password\|2fa_secret` | Sau khi kích hoạt 2FA thành công. |
| `runtime/sessions/links.txt` | URL thanh toán (`pay.openai.com` / GoPay) | Sau khi job Get Link hoàn tất. |
| `runtime/upi_qr/<id>.png` | Ảnh PNG mã QR thanh toán | Sau khi probe UPI QR thành công. |
