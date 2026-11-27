# Codebase Summary

**Cập nhật lần cuối:** 2026-11-27 | **Phiên bản:** 3.0.0

---

## Tổng quan các phân hệ

### 1. Root-Level Domain Modules (Python)

| Module | Trách nhiệm chính | Tăng tốc Rust đi kèm |
|---|---|---|
| **`signup.py`** | Điều phối tổng thể luồng đăng ký: browser/request phase → http phase → bật 2FA → kiểm tra coupon. | — |
| **`browser_phase.py`** | State machine trình duyệt chống phát hiện (Camoufox / Multilogin CDP). | — |
| **`request_phase.py`** | State machine đăng ký thuần HTTP (`curl_cffi` `chrome146`), gọi `/sentinel/req` 1 lần/bước, giải trang `/choose-an-account` & poll sẵn sàng session. | `user-agent-profile-rs` |
| **`http_phase.py`** | Trao đổi OAuth callback và lấy `session_token` + `access_token` sau browser phase. | — |
| **`session_phase.py`** | Đăng nhập lại tài khoản (browser hoặc HTTP) → lấy `accessToken`, `planType` và profile. | — |
| **`session_store.py`** | Cache cookie/session trên đĩa cô lập theo instance DB (`<slug>-<sha256>.json`). | `safe-email-slug-rs` |
| **`session_provider.py`** | Điều phối tái sử dụng session/cookie và revalidate qua HTTP trước khi login mới. | — |
| **`mfa_phase.py`** | Bật TOTP 2FA kiến trúc fail-safe (`on_enroll` lưu secret sớm, idempotent activate). | `totp-helper-rs` |
| **`totp_helper.py`** | Chuẩn hoá secret Base32, sinh mã TOTP 6 số, kiểm tra cửa sổ lệch giờ và tạo URI QR. | `totp-helper-rs` (**2.7x**) |
| **`user_agent_profile.py`** | Đồng bộ `User-Agent`, `sec-ch-ua` GREASE brand và payload `navigator` 25-tuple theo TLS impersonate token. | `user-agent-profile-rs` (**3.5x**) |
| **`sentinel_native.py`** | Cầu nối `ctypes` in-process tới `sentinel_vm.dll` (giải PoW + Turnstile VM + `_so` trong ~1–3ms). | `sentinel_vm.dll` (FFI) |
| **`sentinel_quickjs.py`** | Bộ điều phối Sentinel 3 tầng (`sentinel_vm.dll` → Node QuickJS `sdk.js` → `sentinel_pow`). | — |
| **`sentinel_pow.py`** | Giải thử thách FNV-1a 32-bit 25-tuple (`~S`). | `sentinel-pow-rs` (**5.2x**) |
| **`coupon_check.py`** | Kiểm tra read-only coupon `plus-1-month-free` / `team-1-month-free` và Stripe `payment_pages/{cs}/init` để tạo danh sách badge UI. | `coupon-check-rs` |
| **`mail_providers.py`** | 5 backend nhận OTP: Cloudflare Worker, Outlook Graph, DongVanFB, Gmail Advanced, OutlookCascade. | `mail-providers-rs` (**2.6x**) |
| **`gmail94_integration.py`** | Tích hợp mua mail & nhận OTP từ Gmail94 kèm bước `preflight` kiểm tra số dư. | — |
| **`multilogin_integration.py`** | Tích hợp Multilogin Quick Profile (CDP) và 3 chế độ proxy (Custom / Residential / ISP). | — |
| **`outlook_pool.py`** | Quản lý pool combo Outlook/Hotmail (theo dõi trạng thái available / used / terminal). | — |
| **`payment_link.py`** | Trích xuất checkout URL `pay.openai.com` và link thanh toán GoPay Midtrans. | `payment-link-rs` (**4.1x**) |
| **`pay_upi_http.py`** | Luồng thanh toán UPI India thuần HTTP + chính sách áp dụng proxy theo từng bước. | — |
| **`stripe_token.py`** | Tự động trích xuất cấu hình từ webpack bundle Stripe và tính `js_checksum` / `rv_timestamp`. | `stripe-token-rs` (**4.2x**) |
| **`config.py` / `models.py`** | Khởi tạo cấu hình từ biến môi trường và định nghĩa các schema Pydantic cốt lõi. | — |
| **`cli.py`** | Giao diện dòng lệnh Typer (`web`, `signup`, `enable-2fa`, `totp`, `pool-status`, `import-pool`, `migrate`, `record`). | — |
| **`_expire_check.py`** | Cơ chế kiểm tra hạn sử dụng và chống tua lùi đồng hồ khi chạy từ bản đóng gói `GSH.exe`. | — |

---

### 2. Native Rust Layer (`rust/` + `sentinel_vm.dll`)

Xem chi tiết tại [`rust-hybrid-core.md`](./rust-hybrid-core.md) và [`../rust/PORT_MAP.md`](../rust/PORT_MAP.md).

- **`sentinel_vm.dll`**: Thư viện Rust `cdylib` chạy trực tiếp trong tiến trình Python qua `sentinel_native.py`.
- **10 Crate PyO3 Safe Rust (`#![forbid(unsafe_code)]`)**:
  - `rust/safe-email-slug-rs`
  - `rust/totp-helper-rs`
  - `rust/user-agent-profile-rs`
  - `rust/proxy-format-rs`
  - `rust/sentinel-pow-rs`
  - `rust/stripe-token-rs`
  - `rust/coupon-check-rs`
  - `rust/mail-providers-rs`
  - `rust/payment-link-rs`
  - `rust/codex-oauth-rs`

---

### 3. Web Layer (`web/`)

| Module | Trách nhiệm |
|---|---|
| **`web/server.py`** | Ứng dụng FastAPI, 30+ REST endpoints, xác thực token, khởi tạo `apply_settings()`. |
| **`web/manager.py`** | `JobManager` (Reg + tự động gọi `check_account_coupons`), `SessionJobManager` (Get Session + Coupon badges), `UpiJobManager`, `LinkJobManager`. |
| **`web/proxy_format.py`** | Chuẩn hoá proxy URL/line, sinh `{SID}` ngẫu nhiên và ẩn mật khẩu khi ghi log (chạy trên `proxy-format-rs` **3.0x**). |
| **`web/proxy_pool.py` & `proxy_health.py`** | Xoay vòng proxy, kiểm tra kết nối L4 có giới hạn Semaphore và tự động đánh dấu proxy hỏng. |
| **`web/upi_runner.py`** | Worker bất đồng bộ thực thi luồng lấy mã QR UPI và xuất ảnh PNG. |
| **`web/sse_mux.py` & `auth.py`** | Bộ phân phối sự kiện SSE thời gian thực và middleware xác thực token. |
| **`web/static/`** | Giao diện tĩnh (`index.html`, `app.js`, `session.js`, `upi.js`, `settings.js`, `style.css`), hiển thị badge coupon & bộ lọc copy. |

---

### 4. Database Layer (`db/`)

- **`db/engine.py`**: Quản lý kết nối SQLite chế độ WAL và giao dịch nguyên tử (`transaction()`).
- **`db/schema.py` & `db/migrate.py`**: Định nghĩa bảng và hệ thống nâng cấp phiên bản tự động khi khởi động.
- **`db/repositories.py`**: `SettingsRepository` (Single Source of Truth cho cấu hình runtime), `JobRepository`, `ComboRepository`, `SessionResultRepository`, `ChatGptAccountRepository` và các repository cho iCloud HME.

---

### 5. Subsystems & Packaging

- **`codex_auth/`**: Luồng OAuth PKCE độc lập lấy `auth.json` cho Codex CLI (`oauth.py` tăng tốc bởi `codex-oauth-rs`).
- **`icloud_hme/` & `autoreg/`**: Quản lý vòng đời Apple Hide My Email và hàng đợi tự động đăng ký.
- **`scripts/`**: Bộ công cụ đóng gói `GSH.exe` và `GSH-Setup.exe` (`build_exe.py`, `gsh.spec`, `exe_entry.py`, `installer.iss`).
- **`test/`**: Hệ thống script xác minh cú pháp, luồng đăng ký, badge coupon và độ chính xác của toàn bộ 10 crate Rust (`syntax_check.py`, `check_register_flow_upgrade.py`, `check_coupon_badges.py`, `check_wave1_rust_ports.py`, `check_wave2_rust_ports.py`, `check_build_exe_ascii_safe.py`).
