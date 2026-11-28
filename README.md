# gpt_signup_hybrid (GSH v3.1.0)

Nền tảng tự động hoá khép kín vòng đời tài khoản ChatGPT theo kiến trúc **Hybrid Python 3.13 + Safe Rust Core**:
**đăng ký hàng loạt → thực thi Sentinel VM in-process (`sentinel_vm.dll`) → kích hoạt 2FA (TOTP) → kiểm tra Coupon & phương thức thanh toán 0đ (Badge UI) → sinh mã QR UPI AutoPay ₹0 Trial → theo dõi quét QR realtime & báo nâng cấp Plus qua Telegram**, vận hành qua Web UI cục bộ, CLI hoặc Docker Desktop.

> **Phiên bản:** `v3.1.0` · **Runtime:** Python `3.13` + Safe Rust (`rustc 1.97+`, PyO3 `abi3-py39` + `sentinel_vm.dll`) · **Web:** FastAPI + Vanilla JS (SSE Realtime) · **Database:** SQLite WAL (`runtime/data.db`) · **Container:** Docker Multi-Stage (`amd64` / `arm64`)

---

## Mục lục

1. [Tổng quan & Tính năng cốt lõi](#1-tổng-quan--tính-năng-cốt-lõi)
2. [Những cập nhật mới nhất (v3.1.0)](#2-những-cập-nhật-mới-nhất-v310)
3. [Đặc tả kỹ thuật kiến trúc hệ thống](#3-đặc-tả-kỹ-thuật-kiến-trúc-hệ-thống)
4. [Luồng hoạt động chi tiết (Mermaid Diagrams)](#4-luồng-hoạt-động-chi-tiết-mermaid-diagrams)
   - [4.1 Luồng Đăng ký hàng loạt, 2FA & Dò Coupon 0đ](#41-luồng-đăng-ký-hàng-loạt-2fa--dò-coupon-0đ)
   - [4.2 Luồng Thanh toán UPI AutoPay ₹0 Trial, Polling QR & Telegram](#42-luồng-thanh-toán-upi-autopay-0-trial-polling-qr--telegram)
   - [4.3 Kiến trúc Docker Multi-Stage & Persistence](#43-kiến-trúc-docker-multi-stage--persistence)
5. [Lõi tăng tốc Native Rust (`sentinel_vm.dll` + 10 PyO3 Crates)](#5-lõi-tăng-tốc-native-rust-sentinel_vmdll--10-pyo3-crates)
6. [Cài đặt nhanh từ GitHub Release](#6-cài-đặt-nhanh-từ-github-release)
7. [Hướng dẫn cài đặt thủ công chi tiết (Manual Setup)](#7-hướng-dẫn-cài-đặt-thủ-công-chi-tiết-manual-setup)
   - [7.1 Yêu cầu hệ thống & công cụ nền](#71-yêu-cầu-hệ-thống--công-cụ-nền)
   - [7.2 Cài đặt từng bước trên Windows (PowerShell)](#72-cài-đặt-từng-bước-trên-windows-powershell)
   - [7.3 Cài đặt từng bước trên Linux / macOS](#73-cài-đặt-từng-bước-trên-linux--macos)
   - [7.4 Các gói & dịch vụ cài thêm theo nhu cầu](#74-các-gói--dịch-vụ-cài-thêm-theo-nhu-cầu)
8. [Đặc tả & Cấu hình Proxy chi tiết](#8-đặc-tả--cấu-hình-proxy-chi-tiết)
9. [Hướng dẫn cài đặt & vận hành bằng Docker Desktop](#9-hướng-dẫn-cài-đặt--vận-hành-bằng-docker-desktop)
10. [Cấu hình Runtime (SQLite Settings Store)](#10-cấu-hình-runtime-sqlite-settings-store)
11. [Tham chiếu CLI & Đóng gói `GSH.exe`](#11-tham-chiếu-cli--đóng-gói-gshexe)
12. [Cấu trúc thư mục & Mã nguồn](#12-cấu-trúc-thư-mục--mã-nguồn)
13. [Kiểm thử & Gate chất lượng](#13-kiểm-thử--gate-chất-lượng)
14. [Tài liệu chuyên sâu (`docs/`) & Bảo mật](#14-tài-liệu-chuyên-sâu-docs--bảo-mật)

---

## 1. Tổng quan & Tính năng cốt lõi

| Phân hệ | Đặc tả kỹ thuật |
|---|---|
| **Reg (Batch Signup)** | Đăng ký tài khoản song song (`1` → `200` worker): hỗ trợ **Camoufox 0.4.11**, **Multilogin X Quick Profile (CDP)** và **Pure HTTP (`curl_cffi` TLS profile `chrome146`)**. Chuẩn hoá chuỗi bước `email → password → email OTP → profile → OAuth callback → session → TOTP 2FA → coupon probe`. |
| **Sentinel 3-Tier Engine** | **Tầng 1:** `sentinel_vm.dll` (Rust FFI in-process trên Windows x64, `~1–3 ms`/challenge, sinh đồng thời PoW `p` + Turnstile VM `t` + Session Observer `_so` trong 1 lần gọi `/sentinel/req`). **Tầng 2:** Node.js runtime thực thi `openai_sentinel_quickjs.js` (trên Linux/macOS/Docker). **Tầng 3:** `sentinel-pow-rs` (Safe Rust PyO3 FNV-1a 25-tuple, nhanh hơn Python `5.2x`). |
| **Unified UPI AutoPay ₹0 Engine** | Engine giao thức thống nhất `upi_protocol.py` hỗ trợ đủ 3 đường thanh toán `cpmt_*`, `oaics_*`, `cs_*`. Kiểm tra nghiêm ngặt `amount == 0` (chỉ tạo QR cho tài khoản có ưu đãi ₹0 trial), đồng bộ `tax_region` Ấn Độ, khởi tạo AutoPay Mandate (`fam=1.00`, hạn mức trần `199900` paise) với `confirm_mode=pm_id`, song song hoá Step `3b/4/5a`, giữ kết nối HTTP/2 theo sticky SID và xoay mới cả SID + hồ sơ thanh toán Ấn Độ khi Phase Restart. |
| **Live QR Polling & Telegram 2-Stage** | Tự động theo dõi trạng thái gói cước (`_auto_poll_plan_until_plus` ở backend + `startPlanPoll` ở frontend) ngay khi mã QR đang còn hạn và thêm `120s` sau khi hết hạn. Gửi ảnh QR PNG sang Telegram kèm caption tài khoản; ngay khi phát hiện khách quét thành công lên Plus, tự động **reply trực tiếp vào tin nhắn QR** kèm khối `<tg-spoiler>email|password|secret</tg-spoiler>`. |
| **Coupon & Payment Badges** | Hậu kiểm read-only trên cả tab **Reg** và **Get Session** (`accounts/check`, `promo_campaign/check_coupon`, `payment_pages/{cs}/init`), phân loại bitmask bằng `coupon-check-rs` để hiển thị nhãn `TRIAL 0Đ`, `MOMO TRIAL 0Đ`, `APPLE PAY`, `GPAY`, `CARD`, `LINK`, `GOPAY`, `PAYPAL`, `UPI`, `TEAM TRIAL` và lọc copy theo nhóm. |
| **Get Session & Get Link** | Đăng nhập lại bằng trình duyệt hoặc HTTP (tái sử dụng cookie qua `SessionStore`), trích xuất JWT `accessToken`, gói cước hiện tại (`free`/`plus`/`team`) và lấy link thanh toán `pay.openai.com` / GoPay Midtrans (`payment-link-rs` nhanh hơn `4.1x`). |
| **SQLite WAL Persistence** | Mọi cấu hình runtime (`settings`), danh sách job (`signup`, `session`, `upi`, `link`), log tiến trình (`job_logs`), combo Outlook và trạng thái `_plus_cache` đều lưu bền vững trong `runtime/data.db` và tự động khôi phục khi khởi động lại server. |

---

## 2. Những cập nhật mới nhất (v3.1.0)

Bản phát hành **v3.1.0** nâng cấp toàn diện phân hệ thanh toán UPI QR, hiệu năng mạng/trình duyệt, khả năng phục hồi SQLite và đóng gói Docker Desktop:

1. **Chuẩn hoá Giao thức UPI AutoPay ₹0 (`upi_protocol.py` + `upi_verify.py`)**
   - Bắt buộc xác minh `total == 0` paise khi bật `promo=true`; từ chối sớm các phiên trả về `199900` paise (`₹1,999.00`) không có trial `0đ` để không sinh QR thu phí nhầm.
   - Chuyển chế độ xác nhận mặc định sang `upi.confirm_mode = "pm_id"` kết hợp đồng bộ `tax_region` Ấn Độ, `SetupIntent` AutoPay Mandate (`fam=1.00`) và kiểm định `<meta id="payload">` từ trang hướng dẫn `payments.stripe.com`.
2. **Tối ưu Tốc độ Pipeline UPI (Giảm 25–45 giây/job)**
   - **Song song hoá Step 3b + Step 4 + Step 5a (`asyncio.gather`):** Chạy đồng thời bước xác minh thụ động Stripe (`Step 3b`), khởi tạo `elements` + `tax_region` + `checkout/snapshot` (`Step 4`) và trích xuất `StripeTokenConfig` (`Step 5a`).
   - **Cache RAM 30 phút cho `StripeTokenConfig` (`stripe_token.py`):** Lưu cấu hình `shift / rv / sv` trên bộ nhớ tiến trình (`_MEM_CONFIG_CACHE`), rút thời gian Step 5a từ job thứ 2 trở đi xuống **`0 ms`**.
   - **Warm Chromium Browser Pool (`upi_browser_assist.py`):** Giữ tiến trình Chromium ấm theo worker thread (`_PW_TLS`), mỗi job chỉ mở `BrowserContext(proxy=...)` cô lập và đóng context sau khi lấy token, loại bỏ hoàn toàn chi phí cold-start trình duyệt mỗi job.
   - **HTTP/2 Connection Keep-Alive theo Sticky Proxy (`web/upi_runner.py`):** Khi sử dụng sticky proxy (`-sid-<8hex>-t-5`), `_RotatingSession.bind_sticky_proxy()` giữ nguyên kết nối TLS + HTTP/2 xuyên suốt `checkout → init → elements → pm-create → confirm → approve`, chỉ mở lại kết nối khi xoay sang SID mới hoặc khôi phục lỗi TLS.
   - **Offload Render ảnh QR sang Worker Thread:** Chuyển bước vẽ PNG và gắn nhãn email (`qrcode` + `Pillow`) sang `asyncio.to_thread` để không giữ event loop khi chạy hàng loạt luồng song song.
3. **Cơ chế Phase Restart sạch dấu vết & Chuẩn hoá Proxy NovProxy**
   - Tự động chuyển các dòng proxy NovProxy `socks5://...:443` sang `http://...:1000` và bơm hậu tố phiên cố định `-sid-<8hex>-t-5` (TTL 5 phút) để giữ nguyên 1 địa chỉ IP Ấn Độ trong suốt 1 phiên checkout.
   - Khi gặp lỗi phiên ở bước Approve và kích hoạt Phase Restart (`restart_count > 0`), hệ thống xoay đồng thời **SID proxy mới** (IP exit mới) và **hồ sơ thanh toán Ấn Độ mới** (`random_india_profile()`).
4. **Polling Quét QR Realtime, Phục hồi SQLite & Telegram Reply 2 Giai đoạn**
   - Theo dõi gói cước trực tiếp ngay trong lúc mã QR đang hiển thị (mỗi `15s` ở backend `_auto_poll_plan_until_plus` và `10s` ở frontend `upi.js`) mà không làm hao lượt kiểm tra sau khi hết hạn; tự động fallback kết nối trực tiếp khi kiểm tra gói nếu sticky proxy 5 phút đã hết TTL.
   - Lưu đầy đủ các job UPI (`job_type='upi'`) và log vào SQLite (`jobs`, `job_logs`), tự động khôi phục danh sách QR còn hạn, `_plus_cache` và tiến trình theo dõi sau khi restart Web Server.
   - Sửa nhận diện định dạng ảnh QR theo magic bytes PNG (`\x89PNG\r\n\x1a\n`), truyền kèm `payment_link` khi bấm gửi lại Telegram thủ công, và tự động **reply vào tin nhắn QR gốc trên Telegram** với thông báo `✅ Đã nâng cấp ChatGPT PLUS thành công!` kèm `<tg-spoiler><pre>email|password|secret</pre></tg-spoiler>` ngay khi lên Plus.
5. **Hỗ trợ Docker Desktop Multi-Stage & Standalone Setup**
   - Hoàn thiện `Dockerfile` 2 giai đoạn (`python:3.13-slim-bookworm` + `nodejs` + `xvfb` + `tini` + Playwright `chromium` & `firefox` + `camoufox`), `docker-compose.yml` và `docker-entrypoint.sh`.
   - Cho phép chạy độc lập không phụ thuộc repo nội bộ `Gmail94` (tự động tắt chế độ `gmail94` nếu không cài đặt).

---

## 3. Đặc tả kỹ thuật kiến trúc hệ thống

Hệ thống tuân thủ kiến trúc phân tầng **Hybrid Async Python + Native Safe Rust**: tầng Python đảm nhiệm điều phối bất đồng bộ (`asyncio`), giao tiếp HTTP/2 (`curl_cffi`), tự động hoá trình duyệt (`Camoufox`, `Playwright`, `Multilogin CDP`), SSE streaming và lưu trữ SQLite WAL; tầng Rust xử lý toàn bộ tác vụ tính toán nặng trên CPU, mã hoá, giải mã token và băm dữ liệu.

```mermaid
flowchart TB
    subgraph UI["Tầng Giao diện Web (Vanilla JS + CSS + SSE)"]
        TabReg["Tab Reg (Đăng ký & Coupon Badges)"]
        TabSess["Tab Get Session & Get Link"]
        TabUpi["Tab UPI QR (Countdown & Live Plan Poll)"]
        TabSet["Tab Settings & Proxy Pool"]
        TabHme["Tab iCloud HME & AutoReg"]
    end

    subgraph API["Tầng Web API & Điều phối Job (FastAPI - web/server.py)"]
        AuthMW["Auth Middleware (X-API-Token / Loopback)"]
        SseMux["SSE Multiplexer (/api/sse & /api/upi/stream)"]
        MgrReg["JobManager (Batch Signup)"]
        MgrSess["SessionJobManager & LinkJobManager"]
        MgrUpi["UpiJobManager (QR, SQLite Recovery, Auto-Poll)"]
        MgrHme["HmeRunner & AutoReg Queue"]
    end

    subgraph Engine["Tầng Nghiệp vụ Bất đồng bộ (Python 3.13 Async)"]
        SignupEngine["signup.py / request_phase.py / browser_phase.py"]
        UpiEngine["upi_protocol.py / web/upi_runner.py / upi_verify.py"]
        WarmPool["upi_browser_assist.py (Warm Chromium Context Pool)"]
        CouponEngine["coupon_check.py / session_phase.py / mfa_phase.py"]
        ProxyEngine["proxy_pool.py / proxy_health.py / Sticky SID HTTP2"]
        MailEngine["mail_providers.py (Cascade / DongVanFB / Graph / Worker)"]
        TgNotify["web/telegram_notifier.py (QR Photo + Plus Reply)"]
    end

    subgraph RustCore["Tầng Tăng tốc Native Rust (#![forbid(unsafe_code)])"]
        SentDll["sentinel_vm.dll (Win64 FFI ~1-3ms) / Node VM (Linux)"]
        Pyo3Crates["10 Crates PyO3 abi3-py39 (31 hàm, 6442 test cases)"]
    end

    subgraph Storage["Tầng Lưu trữ Bền vững (SQLite WAL - runtime/data.db)"]
        DbSettings["Bảng settings (Single Source of Truth)"]
        DbJobs["Bảng jobs & job_logs (signup, session, upi, link)"]
        DbAccounts["Bảng session_results, outlook_combos, chatgpt_accounts"]
        DiskFiles["runtime/sessions/*.json, accounts.txt, runtime/upi_qr/*.png"]
    end

    UI -->|"REST /api/* + EventSource"| AuthMW
    AuthMW --> SseMux
    AuthMW --> MgrReg & MgrSess & MgrUpi & MgrHme

    MgrReg --> SignupEngine & CouponEngine & MailEngine & ProxyEngine
    MgrSess --> CouponEngine & ProxyEngine
    MgrUpi --> UpiEngine & WarmPool & ProxyEngine & TgNotify

    SignupEngine <--> SentDll & Pyo3Crates
    UpiEngine <--> SentDll & Pyo3Crates
    CouponEngine <--> Pyo3Crates
    ProxyEngine <--> Pyo3Crates
    MailEngine <--> Pyo3Crates

    MgrReg & MgrSess & MgrUpi & MgrHme --> DbSettings & DbJobs & DbAccounts
    SignupEngine & UpiEngine --> DiskFiles
```

---

## 4. Luồng hoạt động chi tiết (Mermaid Diagrams)

### 4.1 Luồng Đăng ký hàng loạt, 2FA & Dò Coupon 0đ

```mermaid
sequenceDiagram
    autonumber
    actor User as Người vận hành
    participant Web as FastAPI + JobManager
    participant Proxy as Proxy Pool ({SID} Health Probe)
    participant Auth as auth.openai.com / chatgpt.com
    participant VM as Sentinel Engine (DLL / Node VM)
    participant Mail as Mail Provider (Cascade / Worker)
    participant Stripe as api.stripe.com (Read-Only Probe)
    participant DB as SQLite WAL + Output Files

    User->>Web: POST /api/jobs (combos, mode, concurrency)
    Web->>Proxy: acquire_live_proxy() + kiểm tra kết nối L4
    Proxy-->>Web: Concrete Proxy URL (IP sạch)
    Web->>Auth: Khởi tạo OAuth Authorize + lấy CSRF & Device ID
    Web->>VM: Giải thử thách Sentinel (/sentinel/req 1 lần/bước)
    VM-->>Web: Openai-Sentinel-Token + So-Token (~1-3ms)
    Web->>Auth: Đăng ký email + mật khẩu (/api/accounts/user/register)
    Auth-->>Mail: Gửi mã OTP 6 chữ số tới hộp thư
    Web->>Mail: Poll hộp thư + extract_otp() (mail-providers-rs)
    Mail-->>Web: Mã OTP hợp lệ
    Web->>Auth: Xác thực OTP + Điền hồ sơ (/api/accounts/create_account)
    Web->>Auth: Theo chuỗi OAuth Callback → lấy session_token & accessToken
    opt Bật 2FA TOTP (mfa_phase.py + totp-helper-rs)
        Web->>Auth: Enroll TOTP → lưu secret fail-safe → Activate 2FA
    end
    Web->>Auth: Kiểm tra check_coupon (plus-1-month-free, team-1-month-free)
    Web->>Stripe: Read-only payment_pages/{cs}/init (kiểm tra total == 0)
    Stripe-->>Web: Danh sách phương thức & trạng thái ưu đãi 0đ
    Web->>DB: Ghi session_results, accounts.txt & phát SSE gắn Coupon Badges
    DB-->>User: Hiển thị hoàn tất + bộ lọc Copy theo Badge trên UI
```

### 4.2 Luồng Thanh toán UPI AutoPay ₹0 Trial, Polling QR & Telegram

```mermaid
sequenceDiagram
    autonumber
    actor User as Người vận hành / Người quét QR
    participant Mgr as UpiJobManager (SQLite + Watcher)
    participant Run as upi_runner.py + upi_protocol.py
    participant Chat as chatgpt.com/backend-api
    participant Strp as api.stripe.com + payments.stripe.com
    participant Pool as Warm Chromium + Token RAM Cache
    participant TG as Telegram Bot API

    User->>Mgr: POST /api/upi/jobs (email|password|totp_secret)
    Mgr->>Run: Khởi chạy run_upi_qr_probe() + cấp Sticky Proxy (-sid-xxxx-t-5, port 1000)
    Run->>Chat: [Step 1] Login HTTP (anti409 + TOTP MFA) → accessToken
    Note over Run,Strp: Gắn kết nối HTTP/2 Keep-Alive cố định theo Sticky Proxy SID
    Run->>Chat: [Step 2] POST /payments/checkout (promo plus-1-month-free, country=IN)
    Chat-->>Run: Checkout Session (cs_live_... / oaics_... / cpmt_...)
    Run->>Strp: [Step 3] POST /v1/payment_pages/{cs}/init
    Strp-->>Run: Kiểm tra bắt buộc amount == 0 (từ chối ngay nếu 199900 paise)
    par Chạy song song Step 3b + Step 4 + Step 5a (asyncio.gather)
        Run->>Pool: [Step 3b] Xác minh thụ động Stripe (Warm Browser Context)
    and
        Run->>Strp: [Step 4] GET elements/sessions + sync tax_region IN + snapshot
    and
        Run->>Pool: [Step 5a] Đọc StripeTokenConfig (RAM Cache 30 phút → 0ms)
    end
    Run->>Strp: [Step 5b] POST /v1/payment_methods (upi) + confirm (pm_id, AutoPay fam=1.00)
    Run->>Strp: [Step 5c] Đồng bộ trạng thái payment_pages/{cs}
    loop [Step 6] Approve Loop (nếu lỗi phiên → Phase Restart đổi SID + Billing IN mới)
        Run->>Chat: POST /payments/checkout/approve (Sentinel approval token)
    end
    Run->>Strp: [Step 8] Xác minh instructions payload (requires_action, fam=1.00)
    Run->>Mgr: Lưu PNG QR (asyncio.to_thread) + ghi SQLite job_type='upi'
    Mgr->>TG: Giai đoạn 1 - sendPhoto(QR PNG + thông tin hạn quét) → lưu tg_message_id
    loop Polling tự động ngay khi QR đang sống + 120s sau hết hạn
        User->>Strp: Quét mã QR UPI ₹0 AutoPay trên ứng dụng ngân hàng Ấn Độ
        Mgr->>Chat: Kiểm tra /api/auth/session + accounts/check (fallback direct nếu SID hết TTL)
    end
    Chat-->>Mgr: Phát hiện plan_type == "plus" (is_plus = true)
    Mgr->>TG: Giai đoạn 2 - sendMessage(reply_to=tg_message_id, Spoiler email|pass|secret)
    Mgr-->>User: Cập nhật huy hiệu PLUS xanh lá trên Web UI
```

### 4.3 Kiến trúc Docker Multi-Stage & Persistence

```mermaid
flowchart LR
    subgraph Host["Máy Host (Windows Docker Desktop / Linux / macOS)"]
        Browser["Trình duyệt Host (127.0.0.1:8083/?token=...)"]
        EnvFile[".env (Tuỳ chọn override biến môi trường)"]
        NamedVol[("Docker Named Volume: gsh-runtime")]
    end

    subgraph BuildStage["Stage 1: builder (python:3.13-slim-bookworm)"]
        Venv["/opt/venv (requirements.linux.txt + MultiloginSDK)"]
        Browsers["Pre-baked Cache: Playwright Chromium + Firefox + Camoufox + GeoIP"]
    end

    subgraph RunStage["Stage 2: runtime (uid 10001 appuser, shm_size: 2gb)"]
        Init["/usr/bin/tini → docker-entrypoint.sh"]
        Migrate["Auto SQLite Migrate (db/migrate.py)"]
        Xvfb["xvfb-run -a (Màn hình X11 ảo cho Camoufox & Chromium)"]
        App["Uvicorn FastAPI + Node.js v18 (Sentinel VM) + curl_cffi"]
    end

    BuildStage -.->|"COPY /opt/venv & .cache"| RunStage
    EnvFile -.->|"env_file"| RunStage
    Browser <-->|"Port 127.0.0.1:8083:8083"| App
    Init --> Migrate --> Xvfb --> App
    App <-->|"Đọc/Ghi data.db, sessions, upi_qr"| NamedVol
```

---

## 5. Lõi tăng tốc Native Rust (`sentinel_vm.dll` + 10 PyO3 Crates)

Dự án kết hợp thư viện FFI `sentinel_vm.dll` (chạy trực tiếp trong tiến trình Python trên Windows x64 qua `sentinel_native.py`) và **10 crate PyO3 Safe Rust** nằm trong `rust/` (biên dịch chuẩn `abi3-py39`, bật `#![forbid(unsafe_code)]`, tự động fallback về hàm Python thuần nếu chạy trên kiến trúc chưa biên dịch `.pyd`/`.so` hoặc đặt `RUST_ANYTHING_MODE=old`).

| STT | Crate (`rust/*`) | Module Python tương ứng | Các hàm thực thi trên Rust | Kiểm định Parity | Tăng tốc |
|---:|---|---|---|---:|---|
| 1 | `sentinel-pow-rs` | `sentinel_pow.py` | `fnv1a_32`, `solve_pow` (`7.6x`), `generate_requirements_token` | `749 / 749` | **5.2x** |
| 2 | `stripe-token-rs` | `stripe_token.py` | `caesar_shift`, `stripe_encode`, `compute_js_checksum` (`6.6x`) | `690 / 690` | **4.2x** |
| 3 | `payment-link-rs` | `payment_link.py` | `replace_stripe_host`, `extract_cs_session_id`, `is_midtrans_url`, `summarize_stripe_error` | `844 / 844` | **4.1x** |
| 4 | `user-agent-profile-rs` | `user_agent_profile.py` | `sec_ch_ua_for_impersonate`, `user_agent_for_impersonate`, `high_entropy_client_hints`, `common_chrome_headers`, `sentinel_navigator_payload` | `908 / 908` | **3.5x** |
| 5 | `proxy-format-rs` | `web/proxy_format.py` | `sanitize_proxy_text`, `gen_sid`, `has_template`, `materialize_proxy`, `mask_proxy` | `905 / 905` | **3.0x** |
| 6 | `totp-helper-rs` | `totp_helper.py` | `normalize_secret`, `generate_code`, `time_remaining`, `provisioning_uri`, `verify_code` | `991 / 991` | **2.7x** |
| 7 | `mail-providers-rs` | `mail_providers.py` | `extract_otp` (`3.6x`), `is_openai_sender` | `479 / 479` | **2.6x** |
| 8 | `codex-oauth-rs` | `codex_auth/oauth.py` | `extract_account_id` | `447 / 447` | **1.9x** |
| 9 | `safe-email-slug-rs` | `session_store.py` | `safe_email_slug` | `218 / 218` | **1.5x** |
| 10 | `coupon-check-rs` | `coupon_check.py` | `build_coupon_badges` (bitmask zero-alloc) | `211 / 211` | **1.0x** |

---

## 6. Cài đặt nhanh từ GitHub Release

Để cài đặt nhanh không cần thao tác thủ công từng bước, tải gói phát hành mới nhất tại trang **[GitHub Releases (`tmq9999/gpt-signup-hybrid`)](https://github.com/tmq9999/gpt-signup-hybrid/releases)**:

### Cách A — Cài đặt tự động 1 lệnh (Windows / macOS / Linux)

1. Tải gói `gpt-signup-hybrid-v3.1.0-quickstart.zip` từ mục **Releases** và giải nén.
2. Chạy trình cài đặt tự động:
   - **Windows (CMD / PowerShell):**
     ```powershell
     .\setup.bat
     ```
     *(Các lần mở sau chỉ cần nhấp đúp `run.bat`).*
   - **Linux / macOS:**
     ```bash
     bash setup.sh
     ```
3. Mở trình duyệt tại: `http://127.0.0.1:8083/`

### Cách B — Cài đặt nhanh bằng Docker Desktop (Không cần cài Python/Browser trên máy thật)

1. Đảm bảo **Docker Desktop** đang chạy.
2. Tải `gpt-signup-hybrid-v3.1.0-quickstart.zip` (hoặc `git clone https://github.com/tmq9999/gpt-signup-hybrid.git`), mở terminal tại thư mục dự án và chạy:
   ```powershell
   docker compose up -d --build
   ```
3. Truy cập ngay Web UI tại:
   ```text
   http://127.0.0.1:8083/?token=gsh-docker-desktop
   ```

---

## 7. Hướng dẫn cài đặt thủ công chi tiết (Manual Setup)

Nếu muốn tự kiểm soát toàn bộ môi trường ảo `.venv`, trình duyệt và các gói phụ thuộc mà không qua `setup.bat` / `setup.sh`, thực hiện chính xác theo trình tự dưới đây.

### 7.1 Yêu cầu hệ thống & công cụ nền

| Thành phần | Yêu cầu bắt buộc / khuyến nghị | Lý do kỹ thuật |
|---|---|---|
| **Hệ điều hành** | Windows 10/11 (x64), Ubuntu/Debian 22.04+, macOS 13+ | Tương thích Playwright, Camoufox và `curl_cffi`. |
| **Python** | **Python `3.13.x`** *(bắt buộc đúng 3.13)* | `camoufox==0.4.11` và bộ wheel nhị phân hiện tại cố định trên ABI Python 3.13 (chưa hỗ trợ 3.14). |
| **Visual C++ Redistributable** *(Windows)* | Microsoft VC++ 2015–2022 Redistributable (x64) | Cần thiết để nạp thư viện native `sentinel_vm.dll` và `curl_cffi`. |
| **Node.js** *(Linux / macOS)* | **Node.js `18+`** (`node` có trong `PATH`) | Thực thi `openai_sentinel_quickjs.js` khi không chạy trên Windows `sentinel_vm.dll`. |
| **Dung lượng đĩa trống** | Tối thiểu **`3.5 GB`** | Dành cho `.venv`, Playwright Chromium + Firefox, Camoufox + GeoIP database và SQLite WAL. |
| **Rust Toolchain** *(Tuỳ chọn)* | `rustup` + `rustc >= 1.97` + `maturin` | Chỉ cần khi bạn sửa mã nguồn trong `rust/*-rs` và muốn biên dịch lại `.pyd`/`.so`. |

### 7.2 Cài đặt từng bước trên Windows (PowerShell)

```powershell
# Bước 1: Clone mã nguồn và di chuyển vào thư mục gốc dự án
git clone https://github.com/tmq9999/gpt-signup-hybrid.git
cd gpt-signup-hybrid

# Bước 2: Kiểm tra đúng phiên bản Python 3.13 và khởi tạo môi trường ảo .venv
py -3.13 --version
py -3.13 -m venv .venv

# Bước 3: Nâng cấp pip và cài đặt toàn bộ thư viện từ requirements.txt
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Bước 4: Cài đặt MultiloginSDK đi kèm trong repo (bắt buộc cho module multilogin_integration.py)
.\.venv\Scripts\python.exe -m pip install -e .\MultiloginSDK
.\.venv\Scripts\python.exe scripts\check_multilogin_sdk.py

# Bước 5: Tạo junction + file .pth trong site-packages để Python luôn import được package `gpt_signup_hybrid`
New-Item -ItemType Directory -Force -Path ".\.venv\Lib\site-packages\_gpt_signup_hybrid_shim" | Out-Null
cmd /c mklink /J ".\.venv\Lib\site-packages\_gpt_signup_hybrid_shim\gpt_signup_hybrid" "$PWD"
Set-Content -Path ".\.venv\Lib\site-packages\_gpt_signup_hybrid_root.pth" -Value "$PWD\.venv\Lib\site-packages\_gpt_signup_hybrid_shim" -Encoding ASCII

# Bước 6: Cài đặt trình duyệt Playwright (Chromium cho Warm Pool UPI + Firefox cho driver) và Camoufox
.\.venv\Scripts\python.exe -m playwright install chromium firefox
.\.venv\Scripts\python.exe -m camoufox fetch

# Bước 7: Tạo file cấu hình khởi tạo .env và cấu trúc thư mục runtime/
Copy-Item .env.example .env
New-Item -ItemType Directory -Force -Path runtime\profiles\template, runtime\profiles\camoufox_template, runtime\sessions, runtime\outlook_state, runtime\outlook_pool, runtime\har_hybrid, runtime\upi_qr | Out-Null

# Bước 8: Khởi tạo & nâng cấp schema cơ sở dữ liệu SQLite WAL (runtime/data.db)
.\.venv\Scripts\python.exe -m gpt_signup_hybrid migrate

# Bước 9: Khởi chạy Web Server tại http://127.0.0.1:8083/
.\.venv\Scripts\python.exe -m gpt_signup_hybrid web --host 127.0.0.1 --port 8083
```

### 7.3 Cài đặt từng bước trên Linux / macOS

```bash
# Bước 1: Cài đặt công cụ hệ thống (ví dụ trên Ubuntu/Debian)
sudo apt-get update && sudo apt-get install -y python3.13 python3.13-venv nodejs xvfb xauth curl ca-certificates

# Bước 2: Clone repository
git clone https://github.com/tmq9999/gpt-signup-hybrid.git
cd gpt-signup-hybrid

# Bước 3: Tạo .venv bằng Python 3.13 và cài đặt gói phụ thuộc
python3.13 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
grep -ivE '^(#|[[:space:]]*$|pyobjc-core|pyobjc-framework-Cocoa)' requirements.txt > /tmp/requirements.linux.txt
.venv/bin/python -m pip install -r /tmp/requirements.linux.txt

# Bước 4: Cài đặt MultiloginSDK nội bộ
.venv/bin/python -m pip install -e ./MultiloginSDK
.venv/bin/python scripts/check_multilogin_sdk.py

# Bước 5: Nối symlink package gpt_signup_hybrid vào site-packages
SITE_PKG="$(.venv/bin/python -m site --user-site >/dev/null 2>&1; ls -d .venv/lib/python3.13/site-packages)"
mkdir -p "$SITE_PKG/_gpt_signup_hybrid_shim"
ln -sfn "$PWD" "$SITE_PKG/_gpt_signup_hybrid_shim/gpt_signup_hybrid"
echo "$PWD/$SITE_PKG/_gpt_signup_hybrid_shim" > "$SITE_PKG/_gpt_signup_hybrid_root.pth"

# Bước 6: Cài thư viện hệ thống cho trình duyệt + tải Chromium, Firefox & Camoufox
sudo .venv/bin/playwright install-deps chromium firefox   # Chỉ cần trên Linux
.venv/bin/playwright install chromium firefox
.venv/bin/python -m camoufox fetch

# Bước 7: Tạo .env, thư mục runtime và chạy migrate SQLite
cp .env.example .env
mkdir -p runtime/{profiles/template,profiles/camoufox_template,sessions,outlook_state,outlook_pool,har_hybrid,upi_qr}
.venv/bin/python -m gpt_signup_hybrid migrate

# Bước 8: Chạy Web UI (trên Linux server không màn hình, bọc thêm `xvfb-run -a`)
.venv/bin/python -m gpt_signup_hybrid web --host 127.0.0.1 --port 8083
```

### 7.4 Các gói & dịch vụ cài thêm theo nhu cầu

- **Telegram Bot (nhận ảnh QR UPI & thông báo nâng cấp Plus tự động):**
  1. Tạo bot qua `@BotFather` để lấy `Bot Token`.
  2. Lấy `Chat ID` cá nhân hoặc nhóm (hỗ trợ cả Topic trong Supergroup).
  3. Mở Web UI → **UPI QR** hoặc **Settings → Telegram**, nhập `Bot Token` + `Chat ID` và bấm **Test** để lưu vào SQLite.
- **Multilogin X Desktop / Local Launcher *(tuỳ chọn cho chế độ Reg bằng Multilogin)*:**
  - Cài đặt Multilogin X Agent trên máy chạy tool và cấu hình tài khoản/folder trong tab **Settings → Multilogin**.
- **Gmail94 SDK *(tuỳ chọn cho chế độ mua mail tự động Gmail94)*:**
  - Nếu có kho mã nguồn `Gmail94`, đặt cạnh thư mục cha hoặc trỏ biến môi trường `GMAIL94_SDK_PATH=/duong/dan/Gmail94` rồi chạy `pip install -e "$GMAIL94_SDK_PATH"`. Nếu không cài đặt, hệ thống vẫn hoạt động bình thường với tất cả các mail mode khác.
- **Biên dịch lại 10 Crate Rust PyO3 *(tuỳ chọn cho nhà phát triển)*:**
  ```powershell
  .\.venv\Scripts\python.exe -m pip install maturin
  maturin develop --release --manifest-path rust/stripe-token-rs/Cargo.toml
  ```

---

## 8. Đặc tả & Cấu hình Proxy chi tiết

Proxy được quản lý tập trung tại **Settings → Proxies** (lưu vào khóa `proxy.pool` trong bảng `settings` của SQLite) và kiểm tra sống/chết tự động qua `web/proxy_health.py`.

### 8.1 Các định dạng dòng Proxy được hỗ trợ

Bộ phân tích `proxy-format-rs` (`web/proxy_format.py`) tự động nhận diện và chuẩn hoá mọi định dạng phổ biến (mỗi dòng 1 proxy):

```text
# 1. URL chuẩn (HTTP / HTTPS / SOCKS5 / SOCKS5H)
http://username:password@gate.provider.io:1000
socks5h://username:password@gate.provider.io:1080

# 2. Định dạng rút gọn 4 phần (host:port:user:pass)
us.novproxy.io:1000:username:password

# 3. Định dạng đảo ngược (scheme://host:port@user:pass)
http://us.novproxy.io:1000@username:password

# 4. Proxy không xác thực
10.0.0.15:3128

# 5. Mẫu Sticky Session dùng biến {SID} hoặc {sid}
http://username-session-{SID}:password@gate.provider.io:8080
gate.provider.io:3128:user-{sid}:password
```

- Mỗi lần cấp phát proxy mới, `{SID}` / `{sid}` được thay bằng chuỗi hex ngẫu nhiên độ dài `proxy.sid_len` (mặc định `8` ký tự), tạo phiên IP cố định riêng biệt cho từng luồng.
- Nếu proxy trả lỗi xác thực `HTTP 407`, toàn bộ dòng cấu hình được đánh dấu `dead`; nếu chỉ timeout ở exit IP hiện tại, hệ thống tự động xoay `{SID}` mới tối đa `proxy.sid_retry_per_line` lần trước khi chuyển dòng khác.

### 8.2 Yêu cầu Proxy bắt buộc cho từng tác vụ

| Tác vụ | Loại IP yêu cầu | Quốc gia / Vùng | Quy tắc phiên (Session) |
|---|---|---|---|
| **Đăng ký (`Reg`) & `Get Session`** | Residential hoặc ISP sạch | Đa quốc gia (US, SG, VN, JP, EU...) | Nên dùng sticky session `5–10 phút` để giữ nguyên 1 IP từ lúc mở trang đăng ký tới khi hoàn tất 2FA & dò coupon. |
| **UPI QR (`ChatGPT Plus India ₹0 Trial`)** | **Bắt buộc Residential hoặc Mobile** *(tuyệt đối tránh Datacenter)* | **Ấn Độ (`country=IN`)** — hoặc gateway NovProxy định tuyến vùng phù hợp với ưu đãi tài khoản | **Bắt buộc Sticky Session tối thiểu 5 phút**: mọi bước từ `checkout → init → elements → pm-create → confirm → approve` phải đi qua cùng 1 địa chỉ IP. |
| **Get Link (`GoPay` / `Stripe Hosted`)** | Residential theo quốc gia cổng thanh toán | ID (cho GoPay Midtrans) hoặc US/VN/Global | Sticky theo từng job. |

### 8.3 Cơ chế tự động tối ưu Proxy cho NovProxy trên luồng UPI

Khi cấu hình proxy thuộc hệ thống **NovProxy** (`*.novproxy.io`), `web/upi_runner.py` tự động thực hiện 2 bước chuẩn hoá quan trọng:
1. **Chuyển cổng `socks5://...:443` sang `http://...:1000`:** Tránh lỗi rơi kết nối TLS trung gian khi bắt tay đồng thời với `chatgpt.com` và `api.stripe.com`.
2. **Tự động gắn Sticky Session `-sid-<8hex>-t-5`:** Nếu tài khoản proxy chưa có tham số `-sid-`, runner tự gắn `-sid-<ngẫu_nhiên>-t-5` (giữ cố định exit IP trong `5 phút`) và kích hoạt **HTTP/2 Keep-Alive** trên suốt phiên đó. Khi cần Phase Restart do lỗi phiên, hệ thống tự sinh mã `-sid-` mới để đổi sang IP sạch hoàn toàn.

### 8.4 Chính sách điểm áp Proxy (`upi.proxy_from_step`)

| Giá trị `upi.proxy_from_step` | Các bước đi trực tiếp (`DIRECT`) | Các bước đi qua Proxy (`VIA PROXY`) | Khuyến nghị sử dụng |
|---:|---|---|---|
| **`1`** | Không có | `1=login`, `2=checkout`, `3=init`, `4=elements`, `5=confirm`, `6=approve` | Dùng khi muốn đồng nhất IP từ bước đăng nhập đến bước thanh toán. |
| **`2`** *(Mặc định khuyến nghị)* | `1=login` | `2=checkout`, `3=init`, `4=elements`, `5=confirm`, `6=approve` | Đăng nhập nhanh qua mạng gốc (tiết kiệm băng thông proxy), áp IP proxy ngay trước khi tạo phiên `checkout`. |
| **`3`** | `1=login`, `2=checkout` | `3=init`, `4=elements`, `5=confirm`, `6=approve` | Chỉ dùng khi mạng gốc của máy chạy đã cùng quốc gia với phiên checkout. |

---

## 9. Hướng dẫn cài đặt & vận hành bằng Docker Desktop

Dự án cung cấp sẵn [`Dockerfile`](Dockerfile), [`docker-compose.yml`](docker-compose.yml), [`docker-entrypoint.sh`](docker-entrypoint.sh), [`.dockerignore`](.dockerignore) và [`.env.docker.example`](.env.docker.example), đã đóng gói đầy đủ **Python 3.13 + Node.js v18 + Xvfb + Tini + Playwright Chromium & Firefox + Camoufox + GeoIP**.

### 9.1 Khởi chạy nhanh trên Docker Desktop (Windows / macOS / Linux)

```powershell
# 1. (Tuỳ chọn) Tạo file .env nếu muốn đặt mật khẩu token riêng thay cho mặc định `gsh-docker-desktop`
Copy-Item .env.docker.example .env

# 2. Build image multi-stage và khởi chạy container nền
docker compose up -d --build

# 3. Kiểm tra trạng thái container (đợi STATUS chuyển sang `healthy` sau ~35 giây)
docker compose ps

# 4. Xem log khởi động & migration trực tiếp
docker compose logs -f web
```

Sau khi container báo `healthy`, mở trình duyệt tại:
- Mặc định: `http://127.0.0.1:8083/?token=gsh-docker-desktop`
- Nếu đã đổi `GPT_SIGNUP_WEB_TOKEN` trong `.env`: `http://127.0.0.1:8083/?token=<TOKEN_CỦA_BẠN>`

### 9.2 Giải thích thông số kỹ thuật trong `docker-compose.yml`

- **`ports: ["127.0.0.1:8083:8083"]`**: Chỉ mở cổng ra giao diện loopback của máy chủ Docker Desktop, ngăn truy cập trái phép từ mạng LAN bên ngoài.
- **`volumes: [gsh-runtime:/app/gpt_signup_hybrid/runtime]`**: Toàn bộ cơ sở dữ liệu `data.db`, ảnh QR `upi_qr/*.png`, `sessions/*.json` và cấu hình Settings Store đều nằm trên Docker Named Volume `gsh-runtime` — **không bị mất dữ liệu** khi `docker compose down` hoặc rebuild image mới.
- **`shm_size: "2gb"` & `mem_limit: "4g"`**: Cấp đủ bộ nhớ chia sẻ `/dev/shm` để Chromium (Warm Browser Pool) và Firefox/Camoufox chạy ổn định dưới màn hình ảo `Xvfb` mà không bị lỗi crash tab.
- **Chạy kèm tiến trình nền Apple iCloud HME (`--profile hme`):**
  ```powershell
  docker compose --profile hme up -d
  ```

### 9.3 Sao lưu, Khôi phục & Kiểm tra Smoke Test Docker

```bash
# Chạy bộ kiểm định tự động Docker image (CLI, Camoufox/GeoIP offline, uid 10001, migrate, Node.js, Xvfb)
bash scripts/docker-smoke-test.sh

# Sao lưu toàn bộ dữ liệu runtime (data.db + sessions + QR) ra file nén trên máy thật
docker run --rm -v gpt_signup_hybrid_gsh-runtime:/data -v "$PWD":/backup alpine tar czf /backup/gsh-runtime-backup.tgz -C /data .

# Dừng container (giữ nguyên dữ liệu)
docker compose down
```

> **Cảnh báo:** Không chạy `docker compose down -v` trừ khi bạn chủ động muốn xoá sạch toàn bộ cơ sở dữ liệu SQLite trong volume `gsh-runtime`.

---

## 10. Cấu hình Runtime (SQLite Settings Store)

> **Quy tắc kiến trúc bắt buộc:** Bảng `settings` trong `runtime/data.db` (`SettingsRepository` tại [`db/repositories.py`](db/repositories.py)) là **Single Source of Truth** duy nhất cho mọi tham số vận hành. Hệ thống không dùng file cấu hình JSON/YAML rời và không lưu cấu hình vào `localStorage` của trình duyệt.

Một số nhóm khóa cấu hình quan trọng trên giao diện Web UI:

| Nhóm Namespace | Các khóa tiêu biểu | Ý nghĩa vận hành |
|---|---|---|
| **`reg.*`** | `reg.headless`, `reg.browser_engine`, `reg.max_concurrent` | Điều khiển chế độ ẩn/hiện trình duyệt, chọn engine (`camoufox` / `multilogin` / `request`) và số luồng đăng ký song song. |
| **`proxy.*`** | `proxy.pool`, `proxy.probe_endpoint`, `proxy.probe_timeout`, `proxy.max_tries`, `proxy.sid_len`, `proxy.sid_retry_per_line` | Danh sách proxy, kiểm tra sức khoẻ L4 và thông số xoay `{SID}`. |
| **`upi.*`** | `upi.promo`, `upi.confirm_mode` (`pm_id`), `upi.approve_retries`, `upi.approve_delay`, `upi.proxy_from_step`, `upi.verify_instructions`, `upi.local_mandate_enabled`, `upi.browser_approve_fallback`, `upi.passive_captcha_enabled` | Toàn bộ tham số điều khiển pipeline UPI AutoPay ₹0, số lần thử approve, điểm áp proxy và Warm Chromium fallback. |
| **`telegram.*`** | `telegram.bot_token`, `telegram.chat_id`, `telegram.topic_id`, `telegram.enabled` | Cấu hình gửi ảnh QR tự động và phản hồi nâng cấp Plus về Telegram. |

---

## 11. Tham chiếu CLI & Đóng gói `GSH.exe`

### Các lệnh CLI chính

```powershell
python -m gpt_signup_hybrid <command> [options]
```

| Lệnh | Chức năng |
|---|---|
| `web` | Khởi chạy FastAPI Web UI (`--host 127.0.0.1 --port 8083`, thêm `--unsafe-expose-network` nếu bind `0.0.0.0`). |
| `signup` | Đăng ký 1 tài khoản trực tiếp từ dòng lệnh (`--outlook-combo` hoặc `--email` + `--mail-provider`). |
| `enable-2fa` | Bật TOTP 2FA cho tài khoản từ file session JSON (`--session-file`). |
| `totp` | Sinh mã TOTP 6 số hiện tại từ chuỗi Base32 secret. |
| `pool-status` | Xem thống kê kho combo Outlook trong SQLite (`available` / `used` / `terminal`). |
| `import-pool` | Nhập hàng loạt combo từ file văn bản vào SQLite. |
| `migrate` | Chạy nâng cấp schema SQLite idempotent. |
| `record` | Ghi log & HAR phục vụ phân tích luồng thanh toán. |

### Đóng gói file thực thi độc lập trên Windows (`GSH.exe`)

Trình đóng gói [`scripts/build_exe.py`](scripts/build_exe.py) + [`scripts/gsh.spec`](scripts/gsh.spec) tự động gom toàn bộ mã nguồn Python, `web/static/*`, `sentinel_vm.dll`, `openai_sentinel_quickjs.js` và 10 gói PyO3 Rust vào một bản phân phối duy nhất:

```powershell
# Cài đặt công cụ build EXE
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt

# Build bản không giới hạn thời gian sử dụng
.\.venv\Scripts\python.exe scripts/build_exe.py --never-expire

# Build bản giới hạn 48 giờ, bỏ kèm Chromium để thu gọn dung lượng
.\.venv\Scripts\python.exe scripts/build_exe.py --hours 48 --no-bundle-chromium
```

Ngoài ra có thể kích hoạt tự động trên GitHub Actions qua workflow [`.github/workflows/build-exe.yml`](.github/workflows/build-exe.yml) để xuất cả `GSH.exe` và bộ cài `GSH-Setup.exe` (Inno Setup 6).

---

## 12. Cấu trúc thư mục & Mã nguồn

```text
gpt_signup_hybrid/
├── cli.py / __main__.py          # Điểm vào CLI & khởi chạy Web Server
├── config.py / models.py         # Khởi tạo biến môi trường & Pydantic schemas
├── user_agent_profile.py         # Đồng bộ Chrome 146 UA, Client Hints & Navigator 25-tuple
│
├── signup.py                     # Điều phối tổng thể luồng đăng ký + kiểm tra coupon hậu đăng ký
├── browser_phase.py              # State machine trình duyệt (Camoufox / Multilogin CDP)
├── request_phase.py              # State machine đăng ký & đăng nhập thuần HTTP (curl_cffi)
├── http_phase.py                 # Trao đổi OAuth callback & trích xuất session/access token
├── session_phase.py              # Đọc thông tin phiên & kiểm tra gói cước tài khoản (free/plus/team)
├── session_store.py              # Cache phiên đăng nhập theo từng instance DB
├── mfa_phase.py / totp_helper.py # Đăng ký & kích hoạt TOTP 2FA fail-safe
├── coupon_check.py               # Kiểm tra read-only coupon 0đ & phương thức thanh toán Stripe
│
├── upi_protocol.py               # Engine giao thức UPI thống nhất (cpmt_*/oaics_*/cs_*, AutoPay fam=1.00)
├── upi_verify.py                 # Giải mã & kiểm định payload hướng dẫn thanh toán UPI của Stripe
├── upi_browser_assist.py         # Warm Chromium Browser Pool cho xác minh thụ động & approve fallback
├── pay_upi_http.py               # Công cụ CLI thực thi luồng UPI thuần HTTP
├── payment_link.py               # Trích xuất link thanh toán pay.openai.com & GoPay Midtrans
├── stripe_token.py               # Trích xuất hằng số bundle Stripe (cache RAM 30 phút) & tính checksum
│
├── sentinel_native.py            # Cầu nối ctypes tới sentinel_vm.dll (Windows x64 in-process VM)
├── sentinel_quickjs.py           # Điều phối Sentinel 3 tầng + thực thi Node VM fallback
├── sentinel_pow.py               # Giải FNV-1a PoW 25-tuple (tăng tốc bởi sentinel-pow-rs)
│
├── mail_providers.py             # 5 backend nhận OTP (Cascade, DongVanFB, MS Graph, Worker, GmailAdv)
├── gmail94_integration.py        # Tích hợp tuỳ chọn cổng mua mail tự động Gmail94
├── multilogin_integration.py     # Tích hợp Multilogin Quick Profile + Proxy
│
├── web/                          # FastAPI server, Job Managers, Sticky Proxy HTTP/2, Telegram, Static UI
├── db/                           # SQLite WAL engine, schema, auto-migrations & repositories
├── rust/                         # 10 crate PyO3 Safe Rust + PORT_MAP.md + báo cáo kiểm định
├── icloud_hme/ & autoreg/        # Quản lý Apple Hide My Email & tự động đăng ký nối tiếp
├── codex_auth/                   # Công cụ lấy auth.json OAuth PKCE cho Codex CLI
├── scripts/                      # Đóng gói GSH.exe, kiểm tra SDK & smoke test Docker
├── Dockerfile / docker-compose.yml / docker-entrypoint.sh # Bộ triển khai Docker Desktop
├── setup.bat / setup.sh / run.bat # Bộ script cài đặt & khởi chạy nhanh 1 lệnh
├── test/                         # Toàn bộ suite kiểm thử AST, UPI protocol, Rust parity & regression
└── docs/                         # Tài liệu kiến trúc, triển khai, runbook UPI và chuẩn mã nguồn
```

---

## 13. Kiểm thử & Gate chất lượng

Toàn bộ việc kiểm tra cú pháp, giao thức UPI và độ tương thích lõi Rust đều chạy qua các tập tin kiểm thử chuẩn trong `test/`:

```powershell
# 1. Kiểm tra cú pháp AST toàn bộ dự án (377+ file Python)
.\.venv\Scripts\python.exe test\syntax_check.py

# 2. Chạy bộ kiểm thử giao thức UPI AutoPay, Warm Pool, Sticky HTTP/2 & SQLite Recovery (14/14 test cases)
.\.venv\Scripts\python.exe test\test_upi_protocol_suite.py

# 3. Chạy tổng hợp 20 suite hồi quy của phân hệ UPI, QR Polling & Telegram
.\.venv\Scripts\python.exe test\check_all_upi_regressions.py

# 4. Kiểm tra luồng đăng ký, Coupon Badges và 10 crate Rust PyO3
.\.venv\Scripts\python.exe test\check_register_flow_upgrade.py
.\.venv\Scripts\python.exe test\check_coupon_badges.py
.\.venv\Scripts\python.exe test\check_wave1_rust_ports.py
.\.venv\Scripts\python.exe test\check_wave2_rust_ports.py
```

---

## 14. Tài liệu chuyên sâu (`docs/`) & Bảo mật

### Bộ tài liệu chi tiết trong `docs/`

- [`docs/README.md`](docs/README.md) — Trang điều hướng tài liệu toàn dự án (`v3.1.0`).
- [`docs/deployment-guide.md`](docs/deployment-guide.md) — Hướng dẫn triển khai Local, LAN, Docker Desktop, Proxy `{SID}` & build `GSH.exe`.
- [`docs/system-architecture.md`](docs/system-architecture.md) — Kiến trúc phân tầng, lược đồ cơ sở dữ liệu SQLite WAL, UPI Engine & cơ chế phục hồi lỗi.
- [`docs/rust-hybrid-core.md`](docs/rust-hybrid-core.md) — Đặc tả chi tiết `sentinel_vm.dll` và 10 crate PyO3 Safe Rust.
- [`docs/pay_upi_runbook.md`](docs/pay_upi_runbook.md) — Cẩm nang vận hành và gỡ lỗi chuyên sâu cho luồng thanh toán UPI Ấn Độ.
- [`docs/upi_qr_api.md`](docs/upi_qr_api.md) — Tài liệu REST/SSE API cho phân hệ UPI QR (`/api/upi/*` & server độc lập).
- [`docs/codebase-summary.md`](docs/codebase-summary.md) — Bản đồ toàn bộ các module Python, Web, Database và Rust.
- [`docs/project-overview-pdr.md`](docs/project-overview-pdr.md) — Yêu cầu phát triển sản phẩm & chỉ tiêu hiệu năng (`v3.1.0`).
- [`docs/project-roadmap.md`](docs/project-roadmap.md) — Lịch sử phát hành đến `v3.1.0` và lộ trình mở rộng.
- [`docs/code-standards.md`](docs/code-standards.md) — Quy chuẩn mã nguồn, Settings Store bắt buộc và quy trình phân tích đồ thị GitNexus.

### Nguyên tắc bảo mật

- **Xác thực mọi API:** Tất cả route `/api/*` đều kiểm tra `X-API-Token`, `?token=` hoặc cookie `gsh_token`.
- **Mặc định cô lập Loopback:** Cả chế độ chạy trực tiếp và `docker-compose.yml` đều chỉ mở cổng trên `127.0.0.1:8083`; khi cần mở ra mạng ngoài bắt buộc chỉ định rõ `--unsafe-expose-network` và đặt `GPT_SIGNUP_WEB_TOKEN` ngẫu nhiên mạnh.
- **Ẩn thông tin nhạy cảm:** Thông tin xác thực proxy (`mask_proxy`), JWT `accessToken`, `refresh_token` và thông tin tài khoản gửi qua Telegram (`<tg-spoiler>`) đều được che chắn tự động.
- **Kiểm định giá trị ₹0 trước khi xuất QR:** Khi bật chế độ ưu đãi (`promo=true`), hệ thống luôn xác minh `amount == 0` trên phiên khởi tạo trước khi cho phép xác nhận phương thức thanh toán.

---

## License

Private / Internal engineering repository.
