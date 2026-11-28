# System Architecture (`v3.1.0`)

Tài liệu đặc tả kiến trúc phân tầng, luồng điều phối bất đồng bộ, cơ chế tăng tốc Native Rust, pipeline thanh toán **Unified UPI AutoPay ₹0** và lược đồ cơ sở dữ liệu SQLite WAL của **gpt_signup_hybrid (GSH v3.1.0)**.

---

## 1. Sơ đồ Kiến trúc Phân tầng Tổng thể

```mermaid
flowchart TB
    subgraph Frontend["1. Tầng Giao diện (web/static/* — Vanilla JS + SSE)"]
        AppJS["app.js (Batch Signup + Coupon Badge Filter)"]
        SessJS["session.js (Get Session + Get Link)"]
        UpiJS["upi.js (UPI QR + Countdown + Live Plan Poll)"]
        SetJS["settings.js (Write-through Settings Store)"]
        HmeJS["hme.js / autoreg.js (Apple iCloud HME)"]
    end

    subgraph WebAPI["2. Tầng Web API & Job Orchestration (web/server.py + web/manager.py)"]
        Auth["Auth Middleware (X-API-Token / ?token= / Loopback)"]
        SSE["SSE Multiplexer (sse_mux.py)"]
        JM["JobManager (Reg)"]
        SM["SessionJobManager & LinkJobManager"]
        UM["UpiJobManager (SQLite Recovery + _auto_poll_plan_until_plus)"]
        HM["HmeRunner & AutoReg"]
    end

    subgraph Domain["3. Tầng Nghiệp vụ Python 3.13 Async"]
        RegFlow["signup.py · request_phase.py · browser_phase.py · mfa_phase.py"]
        CouponFlow["coupon_check.py · session_phase.py · payment_link.py"]
        UpiFlow["upi_protocol.py · web/upi_runner.py · upi_verify.py"]
        WarmChromium["upi_browser_assist.py (Thread-local Warm Chromium Pool)"]
        TokenCache["stripe_token.py (30-min In-Memory Config Cache)"]
        ProxyNet["proxy_pool.py · proxy_health.py · Sticky-SID HTTP/2 Session"]
        TgBot["web/telegram_notifier.py (2-Stage QR Photo & Plus Reply)"]
    end

    subgraph Rust["4. Tầng Native Safe Rust (#![forbid(unsafe_code)])"]
        VM["sentinel_vm.dll (Win64 ctypes FFI) / Node VM (Linux/Docker)"]
        Crates["10 PyO3 Crates (rust/*-rs: PoW, Stripe, Proxy, TOTP, OTP, UA, Coupon...)"]
    end

    subgraph DB["5. Tầng Lưu trữ SQLite WAL (runtime/data.db)"]
        Tables["settings · jobs · job_logs · session_results · outlook_combos · icloud_*"]
        Artifacts["runtime/sessions/*.json · accounts.txt · runtime/upi_qr/*.png"]
    end

    Frontend -->|"REST + EventSource"| Auth
    Auth --> SSE & JM & SM & UM & HM
    JM --> RegFlow & CouponFlow & ProxyNet
    SM --> CouponFlow & ProxyNet
    UM --> UpiFlow & WarmChromium & TokenCache & ProxyNet & TgBot
    RegFlow & CouponFlow & UpiFlow & ProxyNet <--> VM & Crates
    JM & SM & UM & HM --> Tables
    RegFlow & UpiFlow --> Artifacts
```

---

## 2. Đặc tả Kiến trúc Phân hệ Đăng ký & Coupon Probe

```mermaid
sequenceDiagram
    autonumber
    participant JM as JobManager
    participant Req as request_phase.py / browser_phase.py
    participant Sent as Sentinel 3-Tier Engine
    participant Mail as mail_providers.py
    participant MFA as mfa_phase.py
    participant Cpn as coupon_check.py + coupon-check-rs
    participant SQL as SQLite WAL

    JM->>Req: Khởi chạy run_signup() với Proxy đã qua kiểm tra L4
    Req->>Sent: get_sentinel_tokens() (1 lần gọi /sentinel/req duy nhất mỗi bước)
    Sent-->>Req: Token PoW + Turnstile VM + _so (~1-3ms trên sentinel_vm.dll)
    Req->>Mail: Chờ mã OTP email + trích xuất bằng mail-providers-rs
    Mail-->>Req: OTP 6 số
    Req-->>JM: Hoàn tất tạo tài khoản + lấy session_token & accessToken
    JM->>MFA: Enroll TOTP → lưu secret sớm (fail-safe) → Activate 2FA
    JM->>Cpn: check_account_coupons(accessToken) (Read-Only)
    Cpn-->>JM: Danh sách nhãn Coupon & Phương thức thanh toán 0đ
    JM->>SQL: Lưu session_results, jobs, accounts.txt & phát sự kiện SSE
```

### Các bất biến kỹ thuật trên luồng Đăng ký
- **Đồng nhất TLS & Header:** `user_agent_profile.py` (`user-agent-profile-rs`) đảm bảo `User-Agent`, `sec-ch-ua` GREASE brand và 25-tuple `navigator` khớp tuyệt đối với cấu hình TLS của `curl_cffi` (`chrome146`).
- **Fail-safe 2FA:** Callback `on_enroll` ghi ngay chuỗi Base32 TOTP secret xuống đĩa trước khi gửi yêu cầu kích hoạt cuối cùng, ngăn mất tài khoản nếu mạng chập chờn giữa chừng.
- **Read-only Coupon Probe:** Chỉ đọc thông tin khuyến mãi từ `promo_campaign/check_coupon` và `payment_pages/{cs}/init`, không bao giờ gọi `confirm` trên luồng kiểm tra nhãn.

---

## 3. Đặc tả Kiến trúc Unified UPI AutoPay ₹0 Engine

Phân hệ UPI được thiết kế xoay quanh `upi_protocol.py` + `web/upi_runner.py` + `UpiJobManager` với 5 cơ chế tối ưu trọng tâm:

```mermaid
stateDiagram-v2
    [*] --> LoginStep1: Nhận combo email|pass|secret
    LoginStep1 --> CheckoutStep2: Gắn Sticky Proxy (-sid-xxxx-t-5, HTTP/2 Keep-Alive)
    CheckoutStep2 --> StripeInitStep3: Tạo phiên cs_live / oaics / cpmt
    StripeInitStep3 --> RejectedNonZero: amount != 0 (ví dụ 199900 paise)
    StripeInitStep3 --> ParallelPrep: amount == 0 (Đủ điều kiện ₹0 Trial)

    state ParallelPrep {
        Step3b["Step 3b: Passive Verification (Warm Chromium Context)"]
        Step4["Step 4: Elements + Tax Region IN + Snapshot"]
        Step5a["Step 5a: StripeTokenConfig (30m RAM Cache -> 0ms)"]
    }

    ParallelPrep --> ConfirmStep5b: POST /v1/payment_methods + confirm (pm_id, fam=1.00)
    ConfirmStep5b --> ApproveStep6: Refresh payment_pages/{cs}
    ApproveStep6 --> PhaseRestart: Lỗi phiên / đạt ngưỡng thử lại
    PhaseRestart --> CheckoutStep2: Xoay SID Proxy mới + Hồ sơ Billing IN mới
    ApproveStep6 --> VerifyStep8: Approved (HTTP 200)
    VerifyStep8 --> LiveQRPolling: Lưu PNG (to_thread) + SQLite + Gửi Ảnh QR Telegram
    LiveQRPolling --> UpgradedPlus: Phát hiện is_plus == true -> Reply Telegram Spoiler
    RejectedNonZero --> [*]
    UpgradedPlus --> [*]
```

1. **HTTP/2 Sticky-SID Keep-Alive (`_RotatingSession.bind_sticky_proxy`):** Giữ nguyên một phiên `curl_cffi.AsyncSession` cho toàn bộ chuỗi bước đi qua cùng `-sid-`, cắt bỏ 6–8 lượt bắt tay TCP + TLS qua proxy quốc tế.
2. **Song song hoá Step `3b + 4 + 5a` & Cache RAM 30 phút:** Thực thi đồng thời 3 tác vụ độc lập sau `payment_pages/init`; `extract_config_live()` lưu hằng số bundle Stripe vào bộ nhớ tiến trình suốt 30 phút.
3. **Warm Chromium Browser Pool (`upi_browser_assist.py`):** Tái sử dụng trình duyệt Chromium đã khởi động sẵn trong worker thread, chỉ tạo mới `BrowserContext` gắn proxy riêng cho từng job rồi đóng context ngay sau khi hoàn tất.
4. **Polling Quét QR Liên tục & Fallback Mạng Trực tiếp:**
   - Ngay sau khi xuất mã QR, cả frontend (`upi.js`) và backend (`UpiJobManager._auto_poll_plan_until_plus`) chủ động kiểm tra gói cước định kỳ trong suốt thời gian QR còn hạn và thêm `120s` sau khi hết hạn.
   - Trong `check_plan()`, hệ thống ưu tiên lấy `accessToken` mới nhất từ `/api/auth/session`; nếu sticky proxy 5 phút đã hết TTL gây lỗi kết nối ở `fetch_account_entitlement`, hệ thống tự động gọi lại trực tiếp (`proxy=None`) để đảm bảo nhận diện nâng cấp Plus chính xác 100%.
5. **Lưu trữ SQLite & Khôi phục Tự động:** Mọi job UPI được ghi vào bảng `jobs` (`job_type='upi'`) và `job_logs`. Khi khởi động lại Web Server, `UpiJobManager._recover_from_db()` nạp lại toàn bộ lịch sử job, khôi phục `_plus_cache` và kích hoạt lại bộ theo dõi tự động cho các mã QR chưa hết hạn.

---

## 4. Lược đồ Cơ sở dữ liệu SQLite WAL (`runtime/data.db`)

- **`settings`**: Khoá-giá trị JSON (`key TEXT PRIMARY KEY, value TEXT`) — Single Source of Truth cho toàn bộ cấu hình hệ thống.
- **`jobs`**: Lưu vòng đời của cả 4 loại tác vụ (`signup`, `session`, `upi`, `link`), trạng thái (`pending`, `running`, `done`, `error`), dữ liệu đầu ra JSON (`result_json`) và dấu thời gian.
- **`job_logs`**: Lưu tuần tự từng dòng log theo `job_id` để khôi phục trên giao diện Web UI sau khi khởi động lại.
- **`session_results`**: Lưu trữ thông tin phiên đăng nhập, JWT token, trạng thái 2FA và thông tin `coupon_info` theo từng email.
- **`outlook_combos`**: Quản lý kho combo thư điện tử (`available`, `used`, `terminal`) kèm cơ chế cập nhật `refresh_token` an toàn trước khi gọi API.
- **`icloud_accounts`, `icloud_emails`, `icloud_audit_log`, `chatgpt_accounts`**: Phục vụ phân hệ Apple Hide My Email và AutoReg.

---

## 5. Các Bất biến Hệ thống (Key Architectural Invariants)

1. **Settings Store duy nhất:** Mọi tham số runtime đọc/ghi qua `SettingsRepository` trong SQLite; không đọc trực tiếp biến môi trường trong vòng lặp xử lý job.
2. **Không chặn Event Loop:** Mọi thao tác I/O mạng chạy qua `async/await`, các thao tác xử lý ảnh (`qrcode`, `Pillow`) hoặc tự động hoá đồng bộ chạy trong `asyncio.to_thread` / thread pool chuyên biệt.
3. **Cô lập tài nguyên có giới hạn:** Số luồng chạy đồng thời trên mọi Manager và bộ kiểm tra sức khoẻ proxy đều được bảo vệ bởi `asyncio.Semaphore`.
4. **Xác thực bắt buộc & Che dấu thông tin nhạy cảm:** Toàn bộ `/api/*` yêu cầu xác thực token; mật khẩu proxy và token nhạy cảm luôn được ẩn trước khi đưa ra log.
