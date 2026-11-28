# Deployment Guide (`v3.1.0`)

Hướng dẫn triển khai đầy đủ cho **gpt_signup_hybrid (GSH v3.1.0)** trên máy cá nhân (Windows / Linux / macOS), mạng LAN nội bộ, **Docker Desktop** và đóng gói file thực thi `GSH.exe`.

---

## 1. Cài đặt nhanh từ GitHub Release

Tải bản phát hành mới nhất tại **[GitHub Releases (`tmq9999/gpt-signup-hybrid`)](https://github.com/tmq9999/gpt-signup-hybrid/releases)**:

- **Windows (1 lệnh):** Giải nén gói `gpt-signup-hybrid-v3.1.0-quickstart.zip` → chạy `.\setup.bat` (các lần sau chạy `.\run.bat`).
- **Linux / macOS (1 lệnh):** Giải nén gói → chạy `bash setup.sh`.
- **Docker Desktop (1 lệnh):** Mở terminal tại thư mục dự án → chạy `docker compose up -d --build` → mở `http://127.0.0.1:8083/?token=gsh-docker-desktop`.

---

## 2. Cài đặt thủ công từng bước (Manual Setup)

### 2.1 Yêu cầu hệ thống

| Hạng mục | Yêu cầu | Ghi chú |
|---|---|---|
| **Python** | **Python `3.13.x`** | Bắt buộc đúng nhánh `3.13` để tương thích `camoufox==0.4.11` và các gói wheel nhị phân. |
| **OS** | Windows 10/11 x64, Ubuntu/Debian 22.04+, macOS 13+ | Trên Windows cần sẵn **Microsoft VC++ 2015–2022 Redistributable (x64)** cho `sentinel_vm.dll`. |
| **Node.js** | **Node.js `18+`** *(Linux / macOS)* | Dùng để thực thi `openai_sentinel_quickjs.js` khi không có `sentinel_vm.dll` của Windows. |
| **Ổ cứng trống** | **`>= 3.5 GB`** | Dành cho `.venv`, Playwright Chromium + Firefox, Camoufox + GeoIP và SQLite WAL. |

### 2.2 Các lệnh cài đặt trên Windows (PowerShell)

```powershell
git clone https://github.com/tmq9999/gpt-signup-hybrid.git
cd gpt-signup-hybrid

# 1. Tạo môi trường ảo Python 3.13 & cài thư viện
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Cài đặt MultiloginSDK nội bộ (đi kèm sẵn trong repo)
.\.venv\Scripts\python.exe -m pip install -e .\MultiloginSDK
.\.venv\Scripts\python.exe scripts\check_multilogin_sdk.py

# 3. Nối junction package `gpt_signup_hybrid` vào site-packages
New-Item -ItemType Directory -Force -Path ".\.venv\Lib\site-packages\_gpt_signup_hybrid_shim" | Out-Null
cmd /c mklink /J ".\.venv\Lib\site-packages\_gpt_signup_hybrid_shim\gpt_signup_hybrid" "$PWD"
Set-Content -Path ".\.venv\Lib\site-packages\_gpt_signup_hybrid_root.pth" -Value "$PWD\.venv\Lib\site-packages\_gpt_signup_hybrid_shim" -Encoding ASCII

# 4. Cài đặt trình duyệt Playwright Chromium + Firefox và Camoufox
.\.venv\Scripts\python.exe -m playwright install chromium firefox
.\.venv\Scripts\python.exe -m camoufox fetch

# 5. Tạo file .env, cây thư mục runtime và chạy migrate SQLite
Copy-Item .env.example .env
New-Item -ItemType Directory -Force -Path runtime\profiles\template, runtime\profiles\camoufox_template, runtime\sessions, runtime\outlook_state, runtime\outlook_pool, runtime\har_hybrid, runtime\upi_qr | Out-Null
.\.venv\Scripts\python.exe -m gpt_signup_hybrid migrate

# 6. Khởi chạy Web UI
.\.venv\Scripts\python.exe -m gpt_signup_hybrid web --host 127.0.0.1 --port 8083
```

### 2.3 Các lệnh cài đặt trên Linux / macOS

```bash
git clone https://github.com/tmq9999/gpt-signup-hybrid.git
cd gpt-signup-hybrid

# Có thể dùng trực tiếp `bash setup.sh` hoặc chạy từng bước:
python3.13 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
grep -ivE '^(#|[[:space:]]*$|pyobjc-core|pyobjc-framework-Cocoa)' requirements.txt > /tmp/requirements.linux.txt
.venv/bin/python -m pip install -r /tmp/requirements.linux.txt
.venv/bin/python -m pip install -e ./MultiloginSDK
.venv/bin/python scripts/check_multilogin_sdk.py

SITE_PKG="$(ls -d .venv/lib/python3.13/site-packages)"
mkdir -p "$SITE_PKG/_gpt_signup_hybrid_shim"
ln -sfn "$PWD" "$SITE_PKG/_gpt_signup_hybrid_shim/gpt_signup_hybrid"
echo "$PWD/$SITE_PKG/_gpt_signup_hybrid_shim" > "$SITE_PKG/_gpt_signup_hybrid_root.pth"

.venv/bin/playwright install chromium firefox
.venv/bin/python -m camoufox fetch

cp .env.example .env
mkdir -p runtime/{profiles/template,profiles/camoufox_template,sessions,outlook_state,outlook_pool,har_hybrid,upi_qr}
.venv/bin/python -m gpt_signup_hybrid migrate
.venv/bin/python -m gpt_signup_hybrid web --host 127.0.0.1 --port 8083
```

---

## 3. Triển khai bằng Docker Desktop / Docker Compose

Bộ tệp triển khai container gồm: `Dockerfile`, `docker-compose.yml`, `docker-entrypoint.sh`, `.dockerignore` và `.env.docker.example`.

```mermaid
flowchart LR
    Compose["docker compose up -d --build"]
    Stage1["Stage 1 builder: /opt/venv + Chromium + Firefox + Camoufox"]
    Stage2["Stage 2 runtime: Python 3.13 + Node.js v18 + Xvfb + Tini (uid 10001)"]
    Vol[("Named Volume: gsh-runtime (/app/gpt_signup_hybrid/runtime)")]
    HostPort["Loopback Host: 127.0.0.1:8083"]

    Compose --> Stage1 --> Stage2
    Stage2 <--> Vol
    Stage2 --> HostPort
```

### 3.1 Khởi chạy chuẩn trên Docker Desktop

```powershell
# (Tuỳ chọn) Copy cấu hình mẫu nếu muốn đổi token riêng
Copy-Item .env.docker.example .env

# Build & chạy nền service `web` (image: gpt-signup-hybrid:latest)
docker compose up -d --build

# Kiểm tra container chuyển sang trạng thái `healthy` (~35 giây)
docker compose ps
```

Mở giao diện Web tại:
- Mặc định: `http://127.0.0.1:8083/?token=gsh-docker-desktop`
- Nếu cấu hình `GPT_SIGNUP_WEB_TOKEN` riêng trong `.env`: `http://127.0.0.1:8083/?token=<GPT_SIGNUP_WEB_TOKEN>`

### 3.2 Vận hành, Backup & Smoke Test Container

```bash
# Chạy kèm worker Apple iCloud HME (opt-in qua profile `hme`)
docker compose --profile hme up -d

# Chạy smoke test kiểm định toàn diện image `gpt-signup-hybrid:latest`
bash scripts/docker-smoke-test.sh

# Sao lưu toàn bộ dữ liệu SQLite + QR + Sessions trong named volume `gsh-runtime`
docker run --rm -v gpt_signup_hybrid_gsh-runtime:/data -v "$PWD":/backup alpine tar czf /backup/runtime-backup.tgz -C /data .

# Dừng container (dữ liệu trong volume `gsh-runtime` được giữ nguyên)
docker compose down
```

- **Kiến trúc phần cứng:** Image build trên Apple Silicon (`arm64`) hoặc x86_64 (`amd64`) khớp trực tiếp với máy chủ. Khi build chéo lên VPS Linux x64 từ máy Mac ARM, dùng `docker buildx build --platform linux/amd64 -t gpt-signup-hybrid:latest .`.
- **Bộ nhớ chia sẻ:** `docker-compose.yml` cấu hình sẵn `shm_size: "2gb"` và `mem_limit: "4g"` cho cả Warm Chromium Pool và Camoufox chạy dưới `xvfb-run -a`.

---

## 4. Đặc tả & Cấu hình Proxy Pool

### 4.1 Định dạng dòng Proxy hỗ trợ (`Settings → Proxies`)

```text
http://user:pass@proxy.example.com:8080
socks5h://user:pass@proxy.example.com:1080
host:port
host:port:user:pass
http://host:port@user:pass
host:port:user-{SID}:pass
http://user-{sid}:pass@proxy.example.com:1000
```

- Biến mẫu `{SID}` / `{sid}` được thay thế tự động bằng mã phiên ngẫu nhiên độ dài `proxy.sid_len` (mặc định `8` ký tự).
- Trên phân hệ **UPI QR** khi dùng **NovProxy** (`*.novproxy.io`), hệ thống tự động:
  1. Đổi `socks5://...:443` sang `http://...:1000`.
  2. Gắn hậu tố phiên cố định `-sid-<8hex>-t-5` (TTL 5 phút) nếu chưa có, đồng thời giữ kết nối **HTTP/2 Keep-Alive** xuyên suốt các bước thanh toán trong cùng phiên đó.
  3. Xoay sang `-sid-` mới + hồ sơ thanh toán Ấn Độ mới nếu phải Phase Restart.

### 4.2 Bảng tham số cấu hình Proxy & UPI trong Settings Store

| Khóa cấu hình (`settings`) | Mặc định | Ý nghĩa |
|---|---|---|
| `proxy.probe_endpoint` | `https://api64.ipify.org` | Endpoint kiểm tra kết nối L4 trước khi đưa proxy vào job. |
| `proxy.probe_timeout` | `6` (giây) | Thời gian chờ tối đa mỗi lần kiểm tra proxy. |
| `proxy.max_tries` | `5` | Số lần xoay proxy/SID tối đa trước khi dừng hoặc chuyển direct. |
| `proxy.sid_len` | `8` | Độ dài mã phiên ngẫu nhiên thay cho `{SID}`. |
| `upi.promo` | `true` | Bắt buộc kiểm tra ưu đãi ₹0 (`amount == 0` paise). |
| `upi.confirm_mode` | `"pm_id"` | Tạo `PaymentMethod` tường minh + AutoPay Mandate `fam=1.00`. |
| `upi.proxy_from_step` | `2` | `1=login` đi trực tiếp, từ `2=checkout` trở đi đi qua sticky proxy. |
| `upi.approve_retries` | `8` | Số lần thử gọi `checkout/approve` mỗi vòng. |
| `upi.verify_instructions` | `true` | Kiểm định `<meta id="payload">` của trang QR Stripe trước khi hoàn tất. |
| `upi.browser_approve_fallback` | `true` | Dùng Warm Chromium Context fallback khi cần xác nhận trình duyệt. |
| `upi.passive_captcha_enabled` | `true` | Sinh token xác minh thụ động Stripe qua Warm Chromium Pool. |

---

## 5. Cấu hình Mail Provider & Telegram

### Mail Providers
- **Outlook Cascade *(khuyến nghị)*:** Combo `email|password|refresh_token|client_id` — ưu tiên DongVanFB, tự fallback sang Microsoft Graph khi lỗi kết nối.
- **DongVanFB / Outlook Graph:** Chạy riêng lẻ từng cổng theo combo 4 trường.
- **Cloudflare Worker:** Nhập `email` + cấu hình Worker Logs URL và API Key cho tên miền riêng hoặc Apple iCloud HME.
- **Gmail Advanced:** Kiểm tra `pre_check` trạng thái `live` và nhận OTP qua endpoint API.
- **Gmail94 *(tuỳ chọn)*:** Hoạt động khi cài đặt thêm gói `gmail94` (qua biến `GMAIL94_SDK_PATH`).

### Telegram Bot (Thông báo QR & Nâng cấp Plus)
1. Mở **Settings → Telegram** (hoặc khung cấu hình trên tab **UPI QR**).
2. Điền `Bot Token`, `Chat ID` (và `Topic ID` nếu gửi vào nhóm chia chủ đề), bật **Enabled** rồi nhấn **Test**.
3. Khi job UPI hoàn tất:
   - **Giai đoạn 1:** Bot gửi ảnh QR PNG kèm hạn sử dụng và link thanh toán.
   - **Giai đoạn 2:** Ngay khi người dùng quét mã và tài khoản nâng cấp lên **ChatGPT Plus**, Bot tự động **reply vào đúng tin nhắn ảnh QR đó** kèm chuỗi `<tg-spoiler>email|password|secret</tg-spoiler>`.

---

## 6. Mở truy cập mạng LAN & Đóng gói Windows `GSH.exe`

### Mở sang mạng LAN nội bộ
```powershell
.\.venv\Scripts\python.exe -m gpt_signup_hybrid web --host 0.0.0.0 --port 8083 --unsafe-expose-network
```
> Luôn đặt biến môi trường `GPT_SIGNUP_WEB_TOKEN` mạnh trước khi mở ra LAN và chỉ sử dụng trong mạng tin cậy (hoặc đứng sau reverse proxy Nginx/Caddy có HTTPS).

### Đóng gói `GSH.exe` độc lập trên Windows
```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe scripts/build_exe.py --never-expire
```
File xuất ra nằm tại `dist/GSH.exe` (tự động đóng gói kèm `sentinel_vm.dll`, `openai_sentinel_quickjs.js`, `web/static/*` và toàn bộ 10 crate PyO3 Rust).

---

## 7. Bộ kiểm thử xác minh sau cài đặt

```powershell
.\.venv\Scripts\python.exe test\syntax_check.py
.\.venv\Scripts\python.exe test\test_upi_protocol_suite.py
.\.venv\Scripts\python.exe test\check_all_upi_regressions.py
.\.venv\Scripts\python.exe test\check_register_flow_upgrade.py
.\.venv\Scripts\python.exe test\check_coupon_badges.py
```
