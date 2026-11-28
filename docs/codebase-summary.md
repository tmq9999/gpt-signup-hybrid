# Codebase Summary

**Cập nhật lần cuối:** 2026-11-28 | **Phiên bản:** 3.1.0

---

## Tổng quan các phân hệ

### 1. Root-Level Domain Modules (Python)

| Module | Trách nhiệm chính | Tăng tốc Rust / Tối ưu đi kèm |
|---|---|---|
| **`signup.py`** | Điều phối tổng thể luồng đăng ký: browser/request phase → http phase → bật 2FA → kiểm tra coupon. | — |
| **`browser_phase.py`** | State machine trình duyệt tự động hoá (Camoufox / Multilogin CDP). | — |
| **`request_phase.py`** | State machine đăng ký & đăng nhập thuần HTTP (`curl_cffi` `chrome146`), gọi `/sentinel/req` 1 lần/bước, giải trang `/choose-an-account` & poll sẵn sàng session. | `user-agent-profile-rs` |
| **`http_phase.py`** | Trao đổi OAuth callback và lấy `session_token` + `access_token` sau browser phase. | — |
| **`session_phase.py`** | Đăng nhập lại tài khoản (browser hoặc HTTP, tự chuẩn hoá proxy URL) → lấy `accessToken`, `planType` và profile. | — |
| **`session_store.py`** | Cache cookie/session trên đĩa cô lập theo instance DB (`<slug>-<sha256>.json`). | `safe-email-slug-rs` |
| **`session_provider.py`** | Điều phối tái sử dụng session/cookie và revalidate qua HTTP trước khi login mới. | — |
| **`mfa_phase.py`** | Bật TOTP 2FA kiến trúc fail-safe (`on_enroll` lưu secret sớm, idempotent activate). | `totp-helper-rs` |
| **`totp_helper.py`** | Chuẩn hoá secret Base32, sinh mã TOTP 6 số, kiểm tra cửa sổ lệch giờ và tạo URI QR. | `totp-helper-rs` (**2.7x**) |
| **`user_agent_profile.py`** | Đồng bộ `User-Agent`, `sec-ch-ua` GREASE brand và payload `navigator` 25-tuple theo TLS profile token. | `user-agent-profile-rs` (**3.5x**) |
| **`sentinel_native.py`** | Cầu nối `ctypes` in-process tới `sentinel_vm.dll` trên Windows x64 (giải PoW + Turnstile VM + `_so` trong `~1–3 ms`). | `sentinel_vm.dll` (FFI) |
| **`sentinel_quickjs.py`** | Bộ điều phối Sentinel 3 tầng (`sentinel_vm.dll` → Node.js VM `openai_sentinel_quickjs.js` → `sentinel_pow`). | — |
| **`sentinel_pow.py`** | Giải thử thách FNV-1a 32-bit 25-tuple (`~S`). | `sentinel-pow-rs` (**5.2x**) |
| **`coupon_check.py`** | Kiểm tra read-only coupon `plus-1-month-free` / `team-1-month-free` và Stripe `payment_pages/{cs}/init` để tạo danh sách badge UI. | `coupon-check-rs` |
| **`upi_protocol.py`** | Engine giao thức UPI thống nhất cho cả Web UI và CLI: hỗ trợ `cpmt_*` / `oaics_*` / `cs_*`, tạo `payment_methods` (`pm_id`), đồng bộ `tax_region` Ấn Độ và AutoPay Mandate (`fam=1.00`). | `stripe-token-rs` |
| **`upi_verify.py`** | Giải mã HTML `payments.stripe.com/upi/instructions/...` và kiểm định `<meta id="payload">` (`requires_action`, `fam=1.00`, hạn QR). | — |
| **`upi_browser_assist.py`** | Quản lý **Warm Chromium Browser Pool** theo worker thread (`_PW_TLS`) cho xác minh thụ động Stripe và browser approve fallback. | Warm Chromium Pool |
| **`stripe_token.py`** | Tự động trích xuất hằng số từ webpack bundle Stripe (**cache RAM 30 phút** `_MEM_CONFIG_CACHE` → `0ms` từ job thứ 2) và tính `js_checksum` / `rv_timestamp`. | `stripe-token-rs` (**4.2x**) |
| **`pay_upi_http.py`** | Công cụ CLI thanh toán UPI India thuần HTTP dựa trên `upi_protocol.py` + `_ProxyPolicy`. | — |
| **`record_pay_upi.py`** | Công cụ ghi HAR, Playwright trace và ảnh chụp từng bước cho luồng checkout UPI. | — |
| **`payment_link.py`** | Trích xuất checkout URL `pay.openai.com` và link thanh toán GoPay Midtrans. | `payment-link-rs` (**4.1x**) |
| **`mail_providers.py`** | 5 backend nhận OTP: Cloudflare Worker, Outlook Graph, DongVanFB, Gmail Advanced, OutlookCascade. | `mail-providers-rs` (**2.6x**) |
| **`gmail94_integration.py`** | Tích hợp tuỳ chọn mua mail & nhận OTP từ Gmail94 (tự fallback an toàn khi chạy độc lập không cài gói `gmail94`). | — |
| **`multilogin_integration.py`** | Tích hợp Multilogin Quick Profile (CDP) và 3 chế độ proxy (Custom / Residential / ISP). | — |
| **`outlook_pool.py`** | Quản lý pool combo Outlook/Hotmail (theo dõi trạng thái available / used / terminal). | — |
| **`config.py` / `models.py`** | Khởi tạo cấu hình từ biến môi trường và định nghĩa các schema Pydantic cốt lõi. | — |
| **`cli.py`** | Giao diện dòng lệnh Typer (`web`, `signup`, `enable-2fa`, `totp`, `pool-status`, `import-pool`, `migrate`, `record`). | — |
| **`_expire_check.py`** | Cơ chế kiểm tra hạn sử dụng khi chạy từ bản đóng gói `GSH.exe`. | — |

---

### 2. Native Rust Layer (`rust/` + `sentinel_vm.dll`)

Xem chi tiết tại [`rust-hybrid-core.md`](./rust-hybrid-core.md) và [`../rust/PORT_MAP.md`](../rust/PORT_MAP.md).

- **`sentinel_vm.dll`**: Thư viện Rust `cdylib` chạy trực tiếp trong tiến trình Python trên Windows x64 qua `sentinel_native.py`.
- **10 Crate PyO3 Safe Rust (`#![forbid(unsafe_code)]`, 31 hàm, 6.442/6.442 cases)**:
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
| **`web/server.py`** | Ứng dụng FastAPI, 35+ REST endpoints, xác thực token, khởi tạo `apply_settings()` và nối `job_repo` cho toàn bộ Job Managers. |
| **`web/manager.py`** | `JobManager` (Reg + Coupon badges), `SessionJobManager` (Get Session + Coupon badges), `UpiJobManager` (lưu/khôi phục `job_type='upi'` từ SQLite, `_plus_cache`, tự động chạy `_auto_poll_plan_until_plus` với fallback direct khi sticky proxy hết hạn), `LinkJobManager`. |
| **`web/upi_runner.py`** | Worker bất đồng bộ thực thi pipeline UPI: chuẩn hoá NovProxy sticky `-sid-<8hex>-t-5` + HTTP `:1000`, giữ kết nối **HTTP/2 Keep-Alive** theo sticky SID, song song hoá Step `3b/4/5a`, xoay SID + billing IN khi Phase Restart và offload vẽ QR PNG qua `asyncio.to_thread`. |
| **`web/telegram_notifier.py`** | Gửi thông báo 2 giai đoạn qua Telegram Bot API: Giai đoạn 1 gửi ảnh QR (nhận diện PNG/SVG qua magic bytes + kèm `payment_link`); Giai đoạn 2 reply trực tiếp vào `tg_message_id` khi tài khoản lên ChatGPT Plus kèm `<tg-spoiler>email\|pass\|secret</tg-spoiler>`. |
| **`web/proxy_format.py`** | Chuẩn hoá proxy URL/line, sinh `{SID}` ngẫu nhiên và ẩn mật khẩu khi ghi log (chạy trên `proxy-format-rs` **3.0x**). |
| **`web/proxy_pool.py` & `proxy_health.py`** | Xoay vòng proxy, kiểm tra kết nối L4 giới hạn Semaphore và tự động đánh dấu proxy hỏng. |
| **`web/sse_mux.py` & `auth.py`** | Bộ phân phối sự kiện SSE thời gian thực và middleware xác thực token. |
| **`web/static/`** | Giao diện tĩnh (`index.html`, `app.js`, `session.js`, `upi.js`, `settings.js`, `style.css`), đếm ngược thời hạn QR, polling gói Plus trực tiếp khi QR đang sống và bộ lọc copy Coupon Badges. |

---

### 4. Database Layer (`db/`)

- **`db/engine.py`**: Quản lý kết nối SQLite chế độ WAL và giao dịch nguyên tử (`transaction()`).
- **`db/schema.py` & `db/migrate.py`**: Định nghĩa bảng và hệ thống nâng cấp phiên bản idempotent khi khởi động.
- **`db/repositories.py`**: `SettingsRepository` (Single Source of Truth cho toàn bộ cấu hình `reg.*`, `proxy.*`, `upi.*`, `telegram.*`, ...), `JobRepository` (lưu trữ cả `signup`, `session`, `upi`, `link`), `ComboRepository`, `SessionResultRepository`, `ChatGptAccountRepository` và các repository cho iCloud HME.

---

### 5. Container, Subsystems & Packaging

- **`Dockerfile` / `docker-compose.yml` / `docker-entrypoint.sh`**: Đóng gói Docker Desktop Multi-Stage (`python:3.13-slim-bookworm` + `nodejs` + `xvfb` + `tini` + Playwright `chromium` & `firefox` + `camoufox`), tự chạy `migrate` và lưu trữ bền vững trên volume `gsh-runtime`.
- **`setup.bat` / `setup.sh` / `run.bat`**: Script cài đặt tự động 1 lệnh trên Windows, Linux và macOS.
- **`codex_auth/`**: Luồng OAuth PKCE độc lập lấy `auth.json` cho Codex CLI (`oauth.py` tăng tốc bởi `codex-oauth-rs`).
- **`icloud_hme/` & `autoreg/`**: Quản lý vòng đời Apple Hide My Email và hàng đợi tự động đăng ký.
- **`scripts/`**: Bộ công cụ đóng gói `GSH.exe` / `GSH-Setup.exe` (`build_exe.py`, `gsh.spec`, `exe_entry.py`, `installer.iss`) và `docker-smoke-test.sh`.
- **`test/`**: Hệ thống script xác minh cú pháp (`syntax_check.py`), giao thức UPI (`test_upi_protocol_suite.py`, `check_all_upi_regressions.py`), luồng đăng ký, badge coupon và độ chính xác của 10 crate Rust.
