# Kiến trúc Hybrid Rust Core (`sentinel_vm.dll` + 10 PyO3 Crates)

Tài liệu kỹ thuật đặc tả lớp tăng tốc Native Rust trong **gpt_signup_hybrid v3.0.0** (triển khai theo **Hướng A — Hybrid PyO3 Core**).

---

## 1. Triết lý thiết kế

Thay vì viết lại các thư viện điều khiển trình duyệt chống phát hiện (Camoufox, Playwright, Multilogin CDP) hay TLS fingerprint (`curl_cffi` BoringSSL) vốn đã tối ưu ở tầng C/C++, dự án phân tách rõ 2 lớp:

1. **Tầng Python Async I/O**: Quản lý vòng đời HTTP/WebSocket/SSE (FastAPI), điều phối browser state machine, quản lý giao dịch SQLite WAL và Settings Store.
2. **Tầng Native Rust CPU/Crypto/Parser**:
   - **`sentinel_vm.dll` (`sentinel_native.py`)**: Giải trực tiếp thử thách bảo mật OpenAI Sentinel (25-tuple PoW `p`, máy ảo bytecode Turnstile `t`, và luồng hành vi Session Observer `_so`) ngay trong tiến trình với độ trễ **1–3ms**.
   - **10 Crate PyO3 Safe Rust (`rust/*-rs`)**: Biên dịch thành native extension (`_native.pyd` / `_native.abi3.so`) cho toàn bộ hàm tính toán mật mã, TOTP, băm PoW, giải mã token Stripe, trích xuất OTP, chuẩn hoá proxy và phân tích JWT/URL.

Mọi crate PyO3 tuân thủ nghiêm ngặt:
- `#![forbid(unsafe_code)]` (0 khối `unsafe` trong toàn bộ `src/port.rs`).
- Khớp 100% hành vi với hàm Python gốc trên toàn bộ tập dữ liệu kiểm thử tự động + bẫy Unicode/Regex (`6.442 / 6.442` recorded cases).
- Tích hợp cơ chế **graceful fallback**: nếu thiếu binary `.pyd` hoặc đặt biến môi trường `RUST_ANYTHING_MODE=old`, ứng dụng tự động chạy hàm Python gốc mà không gián đoạn.

---

## 2. Cơ chế Sentinel 3 tầng (`sentinel_quickjs.py`)

```text
get_sentinel_tokens(session, device_id, flow, include_so=True)
   │
   ├─► [1] Gọi POST /backend-api/sentinel/req ĐÚNG 1 LẦN DUY NHẤT mỗi bước
   │       (đảm bảo mã phiên `c` đồng nhất giữa Openai-Sentinel-Token và Openai-Sentinel-So-Token)
   │
   ├─► [Tầng 1 — Ưu tiên] sentinel_native.solve_challenge() -> sentinel_vm.dll (Rust FFI)
   │       • Giải PoW 25-tuple + Turnstile bytecode VM + sinh chuỗi sự kiện _so in-process (~1-3ms)
   │       • Không tốn chi phí spawn tiến trình con Node.js
   │
   ├─► [Tầng 2 — Dự phòng] Node QuickJS worker (openai_sentinel_quickjs.js + sdk.js 20260810913b)
   │       • Kích hoạt tự động nếu sentinel_vm.dll vắng mặt hoặc gặp opcode mới chưa hỗ trợ
   │
   └─► [Tầng 3 — Dự phòng thuần PoW] sentinel_pow.py + rust/sentinel-pow-rs
           • Tăng tốc vòng lặp FNV-1a 32-bit 25-tuple nhanh hơn Python 5.2x (solve_pow nhanh hơn 7.6x)
```

---

## 3. Bảng tổng hợp 10 Crate PyO3

Bản đồ đồng bộ tự động nằm tại [`../rust/PORT_MAP.md`](../rust/PORT_MAP.md).

| STT | Crate | Module Python | Hàm được bật trên Rust | Cases khớp | Tốc độ thực tế (gồm cả PyO3 boundary) |
|---:|---|---|---|---:|---|
| 1 | `rust/safe-email-slug-rs` | `session_store.py` | `safe_email_slug` | 218 / 218 | **1.5x faster** |
| 2 | `rust/totp-helper-rs` | `totp_helper.py` | `normalize_secret`, `generate_code`, `time_remaining`, `provisioning_uri`, `verify_code` | 991 / 991 | **2.7x faster** (`generate_code` **4.0x**) |
| 3 | `rust/user-agent-profile-rs` | `user_agent_profile.py` | `sec_ch_ua_for_impersonate`, `user_agent_for_impersonate`, `high_entropy_client_hints`, `common_chrome_headers`, `sentinel_navigator_payload` | 908 / 908 | **3.5x faster** (`sentinel_navigator_payload` **5.6x**) |
| 4 | `rust/proxy-format-rs` | `web/proxy_format.py` | `sanitize_proxy_text`, `gen_sid`, `has_template`, `materialize_proxy`, `mask_proxy` | 905 / 905 | **3.0x faster** (`sanitize_proxy_text` **6.6x**) |
| 5 | `rust/sentinel-pow-rs` | `sentinel_pow.py` | `fnv1a_32`, `solve_pow`, `generate_requirements_token` | 749 / 749 | **5.2x faster** (`solve_pow` **7.6x**) |
| 6 | `rust/stripe-token-rs` | `stripe_token.py` | `caesar_shift`, `stripe_encode`, `compute_js_checksum` | 690 / 690 | **4.2x faster** (`compute_js_checksum` **6.6x**) |
| 7 | `rust/coupon-check-rs` | `coupon_check.py` | `build_coupon_badges` | 211 / 211 | **1.0x** (zero-alloc bitmask) |
| 8 | `rust/mail-providers-rs` | `mail_providers.py` | `extract_otp`, `is_openai_sender` | 479 / 479 | **2.6x faster** (`extract_otp` **3.6x**) |
| 9 | `rust/payment-link-rs` | `payment_link.py` | `replace_stripe_host`, `extract_cs_session_id`, `is_midtrans_url`, `summarize_stripe_error` | 844 / 844 | **4.1x faster** (`is_midtrans_url` **5.9x**) |
| 10 | `rust/codex-oauth-rs` | `codex_auth/oauth.py` | `extract_account_id` (`--only`); giữ `build_auth_dot_json` ở Python | 447 / 447 | **1.9x faster** trên hàm bật |

---

## 4. Vận hành, Chuyển đổi Mode & Kiểm định

### Chuyển đổi nhanh tại Runtime (không cần sửa code)

- **Chạy mặc định (ưu tiên Rust, tự fallback nếu thiếu `.pyd`):** không cần đặt biến môi trường.
- **Bắt buộc dùng Rust (raise `ImportError` nếu thiếu `.pyd`):**
  ```powershell
  $env:RUST_ANYTHING_MODE = "new"
  ```
- **Tạm quay về hàm Python gốc cho toàn bộ ứng dụng (để đối chiếu/debug):**
  ```powershell
  $env:RUST_ANYTHING_MODE = "old"
  ```
- **Tạm tắt Rust cho từng module riêng lẻ:**
  ```powershell
  $env:RUST_ANYTHING_UNIT_SENTINEL_POW = "original"
  $env:RUST_ANYTHING_UNIT_STRIPE_TOKEN = "original"
  ```

### Quy trình biên dịch lại khi cập nhật hàm

```powershell
# 1. Biên dịch extension release (LTO bật sẵn)
rust-anything build rust/sentinel-pow-rs

# 2. Đối chiếu toàn bộ recorded cases với hàm gốc
rust-anything diff rust/sentinel-pow-rs

# 3. Đo tốc độ thực tế qua ranh giới PyO3
rust-anything bench rust/sentinel-pow-rs

# 4. Chạy 14 cổng kiểm định bắt buộc (fmt, clippy, cargo test, unsafe=0, literals, behavior)
rust-anything gate rust/sentinel-pow-rs

# 5. Cập nhật bản đồ tổng thể PORT_MAP.md
rust-anything map . --write
```

> **Lưu ý trên Windows khi chạy `record` / `bench`:** Do thư mục gốc chứa file `__init__.py` dùng cho đóng gói Docker, nếu tên thư mục chứa ký tự gạch ngang/chấm (như `gpt_signup_hybrid-3.0.0`), cần tạm đổi tên `__init__.py` trong lúc chạy `rust-anything record` hoặc `bench`, sau đó khôi phục lại ngay để giữ tương thích hoàn toàn.

---

## 5. Đóng gói vào `GSH.exe`

File cấu hình PyInstaller [`../scripts/gsh.spec`](../scripts/gsh.spec) tự động quét:
- `sentinel_vm.dll` và `openai_sentinel_quickjs.js` ở thư mục gốc.
- Mọi thư mục `rust/*/python/*` chứa `__init__.py` và `_native.pyd`.

Khi chạy `GSH.exe`, khối nạp `_rust_anything_<crate>()` trong từng module Python tự định vị thư mục giải nén `_MEIPASS/rust/<crate>/python` và nạp trực tiếp `_native.pyd`.
