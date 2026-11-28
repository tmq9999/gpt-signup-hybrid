# Project Roadmap

**Current Version:** `3.1.0` (cập nhật 2026-11-28) | **Status:** Production-ready Hybrid Python 3.13 + Safe Rust Core + Docker Desktop

---

## Lịch sử các Phiên bản Chính

### Phase 7: Unified UPI AutoPay ₹0, Realtime QR Polling & Docker Desktop (✅ COMPLETE — `v3.1.0`)
**Timeline:** 2026-11-28 | **Status:** Live, stable

- ✅ **Unified UPI Protocol Engine (`upi_protocol.py` + `upi_verify.py`):** Hỗ trợ đồng nhất cả 3 đường thanh toán `cpmt_*`, `oaics_*`, `cs_*`; kiểm tra bắt buộc `amount == 0` paise khi bật `promo=true`; chuẩn hoá `confirm_mode = "pm_id"` + đồng bộ `tax_region` Ấn Độ + AutoPay Mandate (`fam=1.00`).
- ✅ **Tối ưu hoá Tốc độ Pipeline UPI:**
  - Song song hoá Step `3b` (Passive Verification) + Step `4` (Elements & Tax Region) + Step `5a` (Token Config) qua `asyncio.gather`.
  - Bổ sung bộ nhớ đệm RAM 30 phút cho `StripeTokenConfig` (`0ms` từ job thứ 2 trở đi).
  - Bổ sung **Warm Chromium Browser Pool** (`upi_browser_assist.py`) giữ trình duyệt ấm theo worker thread với `BrowserContext` cô lập theo từng proxy.
  - Bổ sung **HTTP/2 Connection Keep-Alive** gắn theo phiên sticky proxy (`-sid-<8hex>-t-5`) và tự động chuẩn hoá NovProxy sang cổng HTTP `1000`.
  - Offload tác vụ vẽ ảnh QR PNG & chèn nhãn email sang worker thread (`asyncio.to_thread`).
- ✅ **Phase Restart Sạch & Bền vững SQLite:**
  - Xoay đồng thời cả mã phiên proxy `-sid-` mới và hồ sơ thanh toán Ấn Độ mới khi Phase Restart.
  - Lưu trữ đầy đủ `job_type='upi'` vào bảng `jobs` / `job_logs`, khôi phục danh sách QR, `_plus_cache` và watcher sau khi restart server.
- ✅ **Live QR Polling & Telegram 2-Stage Notification:**
  - Tự động theo dõi nâng cấp Plus ngay khi QR đang còn hạn + `120s` sau hết hạn (`_auto_poll_plan_until_plus`), tự fallback kết nối trực tiếp nếu sticky proxy hết TTL 5 phút.
  - Gửi ảnh QR PNG sang Telegram (nhận diện magic bytes PNG/SVG + kèm `payment_link`) và tự động **reply trực tiếp vào tin nhắn QR** kèm `<tg-spoiler>email|password|secret</tg-spoiler>` ngay khi lên ChatGPT Plus.
- ✅ **Docker Desktop Multi-Stage & Standalone Installer:**
  - Đóng gói hoàn chỉnh `Dockerfile` 2 giai đoạn (`python:3.13-slim-bookworm` + `nodejs` + `xvfb` + `tini` + Playwright `chromium` & `firefox` + `camoufox`), `docker-compose.yml` và `docker-entrypoint.sh`.
  - Chuẩn hoá `setup.bat`, `setup.sh`, `run.bat` chạy độc lập trên mọi máy mà không phụ thuộc repo riêng tư bên ngoài.

---

### Phase 6: Hybrid Safe Rust Core & Coupon Badges (✅ COMPLETE — `v3.0.0`)
**Timeline:** 2026-11-27 | **Status:** Live, stable

- ✅ Chuẩn hoá toàn diện luồng đăng ký (`email → password → otp → about you → callback → session → 2FA → coupon probe → Done`), đồng bộ TLS `chrome146` + Client Hints, chỉ gọi `/sentinel/req` đúng 1 lần/bước.
- ✅ Tích hợp **Sentinel 3-Tier Engine** với `sentinel_vm.dll` (Rust FFI in-process `~1–3 ms`) kèm Node VM và `sentinel-pow-rs`.
- ✅ Bộ kiểm tra **Coupon & Phương thức thanh toán 0đ (`coupon_check.py`)** gắn nhãn UI (`TRIAL 0Đ`, `MOMO TRIAL 0Đ`, `APPLE PAY`, `GPAY`, `CARD`, `LINK`, `GOPAY`, `PAYPAL`, `UPI`, `TEAM TRIAL`) và bộ lọc copy.
- ✅ Hoàn tất **10 crate PyO3 Safe Rust (`rust/*-rs`)**: `#![forbid(unsafe_code)]`, **31 hàm Rust**, **6.442/6.442 recorded cases khớp 100%**, tự động đóng gói vào `GSH.exe`.
- ✅ Tích hợp chế độ đăng ký **Multilogin X Quick Profile (CDP)**.

---

### Các giai đoạn nền tảng trước đó (`v1.0.0` → `v2.3.0`)

- **v2.3.0:** Quản lý vòng lặp Apple iCloud Hide My Email (`HmeRunner`) và hàng đợi `AutoReg`.
- **v2.2.0:** Phiên bản đầu tiên của phân hệ UPI QR và trích xuất link thanh toán `pay.openai.com` / GoPay.
- **v2.0.0:** Kiến trúc FastAPI + SSE realtime + SQLite WAL (`SettingsRepository` Single Source of Truth) + Proxy Pool `{SID}`.
- **v1.0.0:** Luồng đăng ký kết hợp trình duyệt Camoufox, `curl_cffi`, 5 cổng nhận OTP email và kích hoạt TOTP 2FA.

---

## Bảng Trạng thái Tính năng Hiện hành (`v3.1.0`)

| Hạng mục | Trạng thái | Phiên bản | Ghi chú |
|---|---|---|---|
| **Batch Signup (Camoufox / Multilogin / HTTP)** | ✅ | v3.0.0 | Hỗ trợ 1–200 worker song song |
| **Sentinel 3-Tier (`sentinel_vm.dll` + Node VM + Rust PoW)** | ✅ | v3.0.0 | `~1–3 ms`/challenge trên Windows x64 |
| **10 Crate PyO3 Safe Rust (`rust/*-rs`)** | ✅ | v3.0.0 | 31 hàm, `6.442/6.442` cases PASS |
| **Coupon & Payment Badges UI** | ✅ | v3.0.0 | Read-only probe + lọc copy nhanh |
| **Unified UPI AutoPay ₹0 Engine** | ✅ | v3.1.0 | `pm_id`, `fam=1.00`, chặn sớm `amount != 0` |
| **Warm Chromium Pool & 30m Token Cache** | ✅ | v3.1.0 | Giảm 25–45s độ trễ mỗi job UPI |
| **Sticky-SID HTTP/2 Keep-Alive & Phase Restart** | ✅ | v3.1.0 | Xoay mới cả SID & hồ sơ Ấn Độ khi restart |
| **SQLite UPI Recovery & Live QR Polling** | ✅ | v3.1.0 | Tự động phát hiện lên Plus & khôi phục sau restart |
| **Telegram 2-Stage Notification (Photo + Reply Spoiler)** | ✅ | v3.1.0 | Gửi QR + tự reply thông tin tài khoản khi lên Plus |
| **Docker Desktop Multi-Stage (`gpt-signup-hybrid:latest`)** | ✅ | v3.1.0 | Baked sẵn Chromium, Firefox, Camoufox, Node.js, Xvfb |
| **Windows Standalone Packaging (`GSH.exe`)** | ✅ | v3.0.0+ | PyInstaller + Inno Setup CI workflow |

---

## Định hướng Mở rộng Tiếp theo (`v3.2.0+`)

- [ ] **Tự động dọn dẹp & nén lịch sử log cũ (`job_logs` archival):** Giới hạn kích thước DB khi vượt mốc >500.000 jobs.
- [ ] **Metrics & Prometheus Exporter:** Xuất chỉ số tốc độ tạo tài khoản, tỷ lệ nhận ưu đãi 0đ và tỷ lệ quét QR thành công theo khung giờ.
- [ ] **Hỗ trợ PostgreSQL tuỳ chọn:** Phục vụ mô hình chạy cụm nhiều máy chủ dùng chung một cơ sở dữ liệu trung tâm.
