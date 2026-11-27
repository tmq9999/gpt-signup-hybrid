# gpt_signup_hybrid (GSH v3.0.0)

Hệ thống tự động hoá toàn diện vòng đời tài khoản ChatGPT theo kiến trúc **Hybrid Python + Safe Rust Core**:
**đăng ký hàng loạt → giải Sentinel in-process (`sentinel_vm.dll`) → bật 2FA (TOTP) → tự động kiểm tra Coupon & phương thức thanh toán 0đ (Badge UI) → lấy Session / QR thanh toán**, điều khiển qua Web UI cục bộ hoặc CLI.

> **Version:** 3.0.0 · **Runtime:** Python 3.13 + Safe Rust (`rustc 1.97+`, PyO3 `abi3-py39` + `sentinel_vm.dll`) · **UI:** FastAPI + Vanilla JS (SSE realtime) · **DB:** SQLite WAL

---

## Mục lục

- [Tính năng nổi bật](#tính-năng-nổi-bật)
- [Kiến trúc Hybrid Python + Rust](#kiến-trúc-hybrid-python--rust)
- [Luồng đăng ký & kiểm tra Coupon 0đ](#luồng-đăng-ký--kiểm-tra-coupon-0đ)
- [Danh sách 10 Crate Rust PyO3 (`rust-anything`)](#danh-sách-10-crate-rust-pyo3-rust-anything)
- [Stack công nghệ](#stack-công-nghệ)
- [Cài đặt & khởi chạy](#cài-đặt--khởi-chạy)
- [Web UI & CLI](#web-ui--cli)
- [Cấu hình runtime (Settings Store)](#cấu-hình-runtime-settings-store)
- [Đóng gói Windows EXE (`GSH.exe`)](#đóng-gói-windows-exe-gshexe)
- [Cấu trúc mã nguồn](#cấu-trúc-mã-nguồn)
- [Kiểm thử & Gate chất lượng](#kiểm-thử--gate-chất-lượng)
- [Tài liệu chi tiết (`docs/`)](#tài-liệu-chiến-lược--chi-tiết-docs)
- [Bảo mật](#bảo-mật)

---

## Tính năng nổi bật

| Phân hệ | Mô tả |
|---|---|
| **Reg (Batch Signup)** | Đăng ký ChatGPT song song (1 → 200 luồng): hỗ trợ **Camoufox (anti-detect)**, **Multilogin Quick Profile (CDP)** và **Pure Request (`curl_cffi` `chrome146`)**. Chuẩn hoá flow `email → create password → otp email → about you → callback → get session → enable 2FA → check coupon → Done`. |
| **Sentinel 3-Tier Engine** | **Tầng 1 (Mặc định):** `sentinel_vm.dll` (Rust FFI in-process, ~1–3ms/challenge, giải trọn bộ 25-tuple PoW `p` + Turnstile VM `t` + Session Observer `_so` trong 1 lần gọi `/sentinel/req`). **Tầng 2:** Node QuickJS (`sdk.js` `20260810913b`). **Tầng 3:** `sentinel-pow-rs` (Rust PyO3 FNV-1a 25-tuple, nhanh hơn Python 5.2x). |
| **Coupon & Payment Badges** | Ngay sau khi lấy `accessToken` (cả tab **Reg** và **Get Session**), tự động probe read-only `accounts/check`, `promo_campaign/check_coupon` (`plus-1-month-free`, `team-1-month-free`) và Stripe `payment_pages/{cs}/init` để gắn nhãn: `TRIAL 0Đ`, `MOMO TRIAL 0Đ`, `APPLE PAY`, `GPAY`, `CARD`, `LINK`, `GOPAY`, `PAYPAL`, `UPI`, `TEAM TRIAL`, kèm bộ lọc copy nhanh theo nhóm. |
| **Get Session** | Đăng nhập lại tài khoản (browser hoặc pure HTTP, tích hợp cache `SessionStore` theo instance) → trích xuất session JSON, `accessToken`, `planType` (`free`/`plus`/`team`) và cập nhật badge coupon mới nhất. |
| **UPI QR** | Lấy QR thanh toán UPI cho ChatGPT Plus India thuần HTTP: login → tạo checkout Stripe → sinh `js_checksum`/`rv_timestamp` (tăng tốc bởi `stripe-token-rs` 4.2x) → confirm UPI → render ảnh QR PNG tại local. |
| **Settings Store** | Quản lý proxy pool (`{SID}` sticky rotation + health probe), cấu hình Multilogin, Gmail94, mail providers; lưu trữ tập trung 100% trong bảng SQLite `settings`. |
| **iCloud HME & Get Link** | Quản lý pool Apple Hide My Email + AutoReg tự động, và trích xuất link thanh toán `pay.openai.com` / Midtrans GoPay (`payment-link-rs` nhanh hơn 4.1x). |

### Mail providers hỗ trợ

| Mode | Input format | Ghi chú |
|---|---|---|
| **Outlook Cascade** *(khuyến nghị)* | `email\|password\|refresh_token\|client_id` | Ưu tiên DongVanFB, tự động fallback sang Microsoft Graph khi lỗi mạng/timeout. |
| **DongVanFB Outlook** | `email\|password\|refresh_token\|client_id` | Poll trực tiếp qua API `tools.dongvanfb.net` (đã chuẩn hoá múi giờ UTC+7). |
| **Gmail94** | Chọn số lượng email (1–200) | Tự động kiểm tra số dư (`preflight`), mua order `chatgpt` và poll OTP qua `gmail94_integration.py`. |
| **Cloudflare Worker** | `email` | Nhận OTP qua Worker relay logs API (dùng cho domain riêng / iCloud HME). |
| **Gmail Advanced** | `email\|api_url` hoặc `api_url` | Poll qua API `checkgmail.live` kèm bước `pre_check` trạng thái `mail_status=live`. |

---

## Kiến trúc Hybrid Python + Rust

Dự án áp dụng **Hướng A (Hybrid PyO3 Core)**: giữ tầng điều phối I/O bất đồng bộ (FastAPI, Playwright/Camoufox, Multilogin CDP, `curl_cffi`, SQLite WAL) trên Python và chuyển toàn bộ lõi tính toán CPU, mã hoá, băm, phân tích chuỗi/URL/OTP sang **Safe Rust** (`#![forbid(unsafe_code)]`).

```text
┌──────────────────────────────────────────────────────────────────────────┐
│  Frontend tĩnh (web/static/*.js + style.css) — không bundler              │
│  Reg · Get Session · UPI QR · Settings · Coupon Badge Filters & Copy      │
│          │ REST /api/* (X-API-Token)        │ EventSource /api/sse        │
└──────────┼──────────────────────────────────┼────────────────────────────┘
           ▼                                  ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  web/server.py (FastAPI) + Job Managers (web/manager.py)                  │
│  JobManager · SessionJobManager · UpiJobManager · LinkJobManager · HME    │
└──────────┬──────────────────────────────────┬────────────────────────────┘
           ▼                                  ▼
┌────────────────────────────────────┐  ┌──────────────────────────────────┐
│  Python Async Orchestration        │  │  Native Rust Acceleration Layer  │
│  • signup.py / request_phase.py    │◄─┤  • sentinel_vm.dll (ctypes FFI)  │
│  • browser_phase.py (Camoufox/MLX) │  │    PoW + Turnstile VM + _so      │
│  • session_phase.py / mfa_phase.py │  │  • 10 PyO3 Crates (rust/*-rs)    │
│  • coupon_check.py / payment_link  │  │    31 hàm · #![forbid(unsafe)]   │
│  • mail_providers.py / upi_runner  │  │    6.442/6.442 cases · 10/10 gate│
└──────────┬─────────────────────────┘  └──────────────────────────────────┘
           ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  SQLite WAL (runtime/data.db) — Single Source of Truth                    │
│  settings · jobs · job_logs · outlook_combos · session_results · icloud_* │
└──────────────────────────────────────────────────────────────────────────┘
```

---

## Luồng đăng ký & kiểm tra Coupon 0đ

```text
Email Input / Gmail94 Order
  └─► [1] Authorize Bootstrap + Sentinel Challenge (/sentinel/req — 1 lần duy nhất/bước)
  └─► [2] Create Account + Password (/api/accounts/user/register hoặc form password)
  └─► [3] Send & Validate Email OTP (mail_providers + mail-providers-rs extract_otp)
  └─► [4] About You Profile (/api/accounts/create_account: name + birthdate)
  └─► [5] OAuth Callback & Workspace/Account Interstitial (/choose-an-account → callback)
  └─► [6] Poll Session Readiness (/api/auth/session → session_token + accessToken)
  └─► [7] Enroll & Activate TOTP 2FA (mfa_phase + totp-helper-rs, fail-safe persist)
  └─► [8] Probe Coupon & Stripe Payment Methods (coupon_check + coupon-check-rs)
  └─► [9] Lưu SQLite + runtime/sessions/accounts.txt + đẩy Badge trực tiếp lên Web UI
```

---

## Danh sách 10 Crate Rust PyO3 (`rust-anything`)

Toàn bộ 10 crate nằm trong `rust/`, biên dịch qua `abi3-py39`, cấm hoàn toàn `unsafe` (`#![forbid(unsafe_code)]`), tự động fallback về hàm Python gốc nếu chạy ở môi trường chưa biên dịch `.pyd` (hoặc đặt `RUST_ANYTHING_MODE=old`). Bản đồ chi tiết được duy trì tự động tại [`rust/PORT_MAP.md`](rust/PORT_MAP.md).

| Crate | Module gốc | Các hàm chạy trên Rust | Cases khớp | Tăng tốc (kèm PyO3 call) |
|---|---|---|---:|---|
| `rust/sentinel-pow-rs` | `sentinel_pow.py` | `fnv1a_32`, `solve_pow` (**7.6x**), `generate_requirements_token` | 749 / 749 | **5.2x faster** |
| `rust/stripe-token-rs` | `stripe_token.py` | `caesar_shift`, `stripe_encode`, `compute_js_checksum` (**6.6x**) | 690 / 690 | **4.2x faster** |
| `rust/payment-link-rs` | `payment_link.py` | `replace_stripe_host` (**5.1x**), `extract_cs_session_id`, `is_midtrans_url` (**5.9x**), `summarize_stripe_error` (**4.9x**) | 844 / 844 | **4.1x faster** |
| `rust/user-agent-profile-rs` | `user_agent_profile.py` | `sec_ch_ua_for_impersonate`, `user_agent_for_impersonate`, `high_entropy_client_hints`, `common_chrome_headers`, `sentinel_navigator_payload` | 908 / 908 | **3.5x faster** |
| `rust/proxy-format-rs` | `web/proxy_format.py` | `sanitize_proxy_text`, `gen_sid`, `has_template`, `materialize_proxy`, `mask_proxy` | 905 / 905 | **3.0x faster** |
| `rust/totp-helper-rs` | `totp_helper.py` | `normalize_secret`, `generate_code`, `time_remaining`, `provisioning_uri`, `verify_code` | 991 / 991 | **2.7x faster** |
| `rust/mail-providers-rs` | `mail_providers.py` | `extract_otp` (**3.6x**), `is_openai_sender` | 479 / 479 | **2.6x faster** |
| `rust/codex-oauth-rs` | `codex_auth/oauth.py` | `extract_account_id` (`--only`, **1.9x**); `build_auth_dot_json` giữ ở Python | 447 / 447 | **1.9x faster** |
| `rust/safe-email-slug-rs` | `session_store.py` | `safe_email_slug` | 218 / 218 | **1.5x faster** |
| `rust/coupon-check-rs` | `coupon_check.py` | `build_coupon_badges` (zero-alloc bitmask) | 211 / 211 | **1.0x** (parity) |

**Tổng cộng:** **10/10 crate PASS `rust-anything gate`** · **31 hàm Rust** · **6.442 / 6.442 recorded cases khớp 100%**.

---

## Stack công nghệ

| Thành phần | Công nghệ |
|---|---|
| Backend & Orchestration | Python 3.13 · FastAPI 0.136 · Starlette · Uvicorn · Pydantic 2.13 |
| Native Core & VM | Rust 2024 (`rustc 1.97+`) · PyO3 `0.30` (`abi3-py39`) · `sentinel_vm.dll` (`cdylib` FFI) |
| HTTP & TLS Fingerprint | `curl_cffi` (impersonate `chrome146` đồng bộ Client Hints + UA) · `httpx` |
| Browser Anti-Detect | Camoufox 0.4.11 · Playwright 1.49 · Multilogin X Local Launcher (CDP) |
| Database | SQLite WAL (`runtime/data.db`, auto-migration khi khởi động) |
| Frontend | Vanilla JS (ES6+) + CSS thuần + Server-Sent Events (`/api/sse`) |
| 2FA & QR | `totp-helper-rs` / `pyotp` · `qrcode[pil]` |

---

## Cài đặt & khởi chạy

**Yêu cầu:** Python 3.13, kết nối mạng (lần đầu tải dependencies + trình duyệt). Nếu muốn tự biên dịch lại các crate Rust từ mã nguồn: cài `rustup` (`rustc >= 1.97`) và `rust-anything`.

```bash
# Windows
setup.bat

# macOS / Linux
bash setup.sh
```

**Khởi chạy Web UI (mặc định tại `http://127.0.0.1:8083/`):**

```powershell
# Windows
.\.venv\Scripts\python.exe cli.py web --host 127.0.0.1 --port 8083

# macOS / Linux
.venv/bin/python -m gpt_signup_hybrid web --host 127.0.0.1 --port 8083
```

---

## Web UI & CLI

### Web UI
- Mặc định chỉ bind **loopback (`127.0.0.1:8083`)** và tự động gắn auth token vào trang.
- Khi cần mở ra mạng nội bộ (LAN), bắt buộc truyền cờ xác nhận rõ ràng:
  ```bash
  .venv/bin/python -m gpt_signup_hybrid web --host 0.0.0.0 --port 8083 --unsafe-expose-network
  ```

### CLI Commands

```bash
python -m gpt_signup_hybrid <command>
```

| Lệnh | Mô tả |
|---|---|
| `web` | Khởi chạy Web UI (`--host`, `--port`, `--reload`, `--unsafe-expose-network`). |
| `signup` | Đăng ký 1 tài khoản từ dòng lệnh. |
| `enable-2fa` | Bật TOTP 2FA cho tài khoản từ file session JSON (`--session-file`). |
| `totp` | Sinh mã TOTP 6 số hiện tại từ chuỗi Base32 secret. |
| `pool-status` | Kiểm tra thống kê Outlook combo pool (available / used / terminal). |
| `import-pool` | Import danh sách combo từ file text vào SQLite. |
| `migrate` | Chạy nâng cấp schema SQLite thủ công. |
| `record` | Mở trình ghi log/HAR phục vụ nghiên cứu luồng thanh toán. |

---

## Cấu hình runtime (Settings Store)

> **Quy tắc kiến trúc bắt buộc:** Bảng `settings` trong SQLite (`SettingsRepository` tại `db/repositories.py`) là **single source of truth** duy nhất cho mọi cấu hình runtime. Không dùng file JSON/YAML rời, không lưu cấu hình vào `localStorage`.

- **Backend:** Đọc toàn bộ cấu hình lúc khởi động qua `apply_settings()`, ghi xuyên suốt (write-through) ngay khi thay đổi trên giao diện.
- **Frontend:** Đọc/ghi qua `Settings.get(key)` và `Settings.save(key, value, token)` (`web/static/settings.js`).
- **Thêm cấu hình mới:** Khai báo khóa dạng `namespace.field` vào `_EXACT_KEYS` và `_validate_type_constraint()` trong `db/repositories.py`.
- File `.env` chỉ cung cấp giá trị khởi tạo ban đầu (xem [`.env.example`](.env.example)).

---

## Đóng gói Windows EXE (`GSH.exe`)

Script `scripts/build_exe.py` phối hợp với `scripts/gsh.spec` tự động đóng gói:
- Toàn bộ mã nguồn Python + giao diện tĩnh `web/static/*`
- Native `sentinel_vm.dll` + `openai_sentinel_quickjs.js`
- Toàn bộ 10 gói PyO3 đã biên dịch trong `rust/*/python/*`
- Trình duyệt Chromium (tuỳ chọn) và bộ kiểm tra hạn dùng chống tua giờ (`_expire_check.py`)

```powershell
# Build bản nội bộ không giới hạn thời gian
.\.venv\Scripts\python.exe scripts/build_exe.py --never-expire

# Build bản giới hạn 48 giờ, bỏ kèm Chromium để giảm dung lượng
.\.venv\Scripts\python.exe scripts/build_exe.py --hours 48 --no-bundle-chromium
```

Ngoài ra có thể build tự động trên GitHub Actions qua workflow thủ công `.github/workflows/build-exe.yml` (xuất ra cả `GSH.exe` và bộ cài Inno Setup `GSH-Setup.exe`).

---

## Cấu trúc mã nguồn

```text
gpt_signup_hybrid/
├── cli.py / __main__.py        # CLI & Web server entrypoint
├── config.py / models.py       # Cấu hình bootstrap & Pydantic schemas
├── user_agent_profile.py       # Đồng bộ Chrome 146 UA, GREASE Client Hints & Navigator profile
│
├── signup.py                   # Điều phối luồng đăng ký + kiểm tra coupon hậu đăng ký
├── browser_phase.py            # State machine trình duyệt (Camoufox / Multilogin CDP)
├── request_phase.py            # State machine đăng ký thuần HTTP (curl_cffi)
├── http_phase.py               # Trao đổi OAuth callback & lấy session/access token
├── session_phase.py            # Đăng nhập lại + đọc thông tin gói cước tài khoản
├── session_store.py            # Lưu trữ & tái sử dụng cookie session theo instance
├── mfa_phase.py / totp_helper.py # Đăng ký & kích hoạt TOTP 2FA fail-safe
├── coupon_check.py             # Kiểm tra coupon Plus/Team 0đ & phương thức thanh toán Stripe
│
├── sentinel_native.py          # Cầu nối ctypes tới sentinel_vm.dll (in-process Rust VM)
├── sentinel_quickjs.py         # Điều phối Sentinel 3 tầng + Node QuickJS fallback
├── sentinel_pow.py             # Giải FNV-1a PoW 25-tuple (tăng tốc bởi sentinel-pow-rs)
│
├── mail_providers.py           # 5 backend lấy OTP (Worker, Outlook, DongVanFB, GmailAdv, Cascade)
├── gmail94_integration.py      # Tích hợp cổng mua mail & nhận OTP Gmail94
├── multilogin_integration.py   # Tích hợp Multilogin Quick Profile + Residential/ISP Proxy
├── payment_link.py             # Lấy checkout URL pay.openai.com & GoPay Midtrans
├── pay_upi_http.py             # Luồng thanh toán UPI QR thuần HTTP
├── stripe_token.py             # Giải mã & tính toán js_checksum / rv_timestamp của Stripe
│
├── rust/                       # 10 crate PyO3 Safe Rust + PORT_MAP.md + báo cáo benchmark
├── web/                        # FastAPI server, 4 job managers, proxy pool/health, static UI
├── db/                         # SQLite WAL engine, schema, migrations, repositories
├── icloud_hme/ & autoreg/      # Quản lý Apple Hide My Email & tự động đăng ký
├── codex_auth/                 # Công cụ lấy auth.json OAuth PKCE cho Codex CLI
├── scripts/                    # Đóng gói GSH.exe (build_exe.py, gsh.spec, installer.iss)
├── test/                       # Toàn bộ script kiểm thử (syntax, parity, flow, smoke)
└── docs/                       # Bộ tài liệu kiến trúc, vận hành và quy chuẩn mã nguồn
```

---

## Kiểm thử & Gate chất lượng

Theo quy chuẩn dự án (`AGENTS.md`), mọi bước kiểm tra đều thực thi qua file kiểm thử trong `test/` (không chạy lệnh `python -c` ad-hoc):

```powershell
# Kiểm tra cú pháp AST toàn bộ dự án (366+ file Python)
.\.venv\Scripts\python.exe test/syntax_check.py

# Kiểm tra luồng đăng ký mới, wire headers & sentinel_vm.dll FFI
.\.venv\Scripts\python.exe test/check_register_flow_upgrade.py

# Kiểm tra logic dò coupon & gắn badge thanh toán trên UI/Manager
.\.venv\Scripts\python.exe test/check_coupon_badges.py

# Kiểm tra hoạt động end-to-end của các crate Rust PyO3 (Wave 1 & Wave 2)
.\.venv\Scripts\python.exe test/check_wave1_rust_ports.py
.\.venv\Scripts\python.exe test/check_wave2_rust_ports.py

# Kiểm tra tính tương thích console Windows cp1252 của trình đóng gói EXE
.\.venv\Scripts\python.exe test/check_build_exe_ascii_safe.py

# Chạy cổng kiểm định Rust (fmt, clippy, forbid(unsafe), cargo test, diff 100% cases)
rust-anything gate rust/<ten-crate>
```

---

## Tài liệu chiến lược & chi tiết (`docs/`)

- [`docs/README.md`](docs/README.md) — Chỉ mục tài liệu toàn dự án.
- [`docs/rust-hybrid-core.md`](docs/rust-hybrid-core.md) — Kiến trúc chi tiết lõi Rust (`sentinel_vm.dll` + 10 crate PyO3, hướng dẫn build/enable/disable).
- [`docs/system-architecture.md`](docs/system-architecture.md) — Sơ đồ kiến trúc hệ thống, luồng dữ liệu, cơ chế Sentinel & Coupon Badge.
- [`docs/codebase-summary.md`](docs/codebase-summary.md) — Bản đồ module và phân tách trách nhiệm.
- [`docs/project-overview-pdr.md`](docs/project-overview-pdr.md) — Tổng quan sản phẩm & yêu cầu kỹ thuật (PDR v3.0.0).
- [`docs/deployment-guide.md`](docs/deployment-guide.md) — Hướng dẫn triển khai Local, LAN, Docker và đóng gói EXE.
- [`docs/code-standards.md`](docs/code-standards.md) — Quy chuẩn mã nguồn Python, Rust PyO3, Settings Store & GitNexus.
- [`docs/project-roadmap.md`](docs/project-roadmap.md) — Lộ trình phát triển và lịch sử phiên bản tới v3.0.0.

---

## Bảo mật

- **Xác thực bắt buộc:** Mọi route `/api/*` đều kiểm tra token (`X-API-Token`, `?token=`, hoặc cookie `gsh_token`).
- **Loopback-first:** Mặc định chỉ lắng nghe trên `127.0.0.1`; mở ra mạng ngoài bắt buộc bật `--unsafe-expose-network`.
- **Che giấu thông tin nhạy cảm:** Mật khẩu proxy, API key, refresh token và session JWT tự động được che (`mask_proxy` / redact) trước khi ghi log.
- **Read-only Coupon Probe:** Bước kiểm tra coupon chỉ đọc trạng thái khuyến mãi và danh sách phương thức thanh toán từ phiên khởi tạo, tuyệt đối không tạo hoặc xác nhận giao dịch.

---

## License

Private / Internal use only.
