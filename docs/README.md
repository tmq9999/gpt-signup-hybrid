# gpt_signup_hybrid Documentation (v3.0.0)

Bộ tài liệu kỹ thuật và vận hành chính thức cho **gpt_signup_hybrid (GSH v3.0.0)** — nền tảng tự động hoá vòng đời tài khoản ChatGPT kết hợp Python 3.13 và lõi Safe Rust (`sentinel_vm.dll` + 10 crate PyO3).

---

## Điều hướng nhanh

### Tổng quan sản phẩm & Yêu cầu (PDR)
- **[Project Overview & PDR](./project-overview-pdr.md)** — Tính năng cốt lõi, luồng đăng ký chuẩn, cơ chế kiểm tra Coupon 0đ, yêu cầu phi chức năng và chỉ số vận hành.
- **[Project Roadmap](./project-roadmap.md)** — Lịch sử phát triển từ v1.0.0 → v3.0.0 (Multilogin, Coupon Badges, Hybrid Rust Core) và định hướng mở rộng.

### Kiến trúc & Phát triển mã nguồn
- **[Hybrid Rust Core](./rust-hybrid-core.md)** — Đặc tả `sentinel_vm.dll` (in-process VM) và 10 crate PyO3 Safe Rust (`rust-anything`), kết quả benchmark và cách vận hành.
- **[System Architecture](./system-architecture.md)** — Sơ đồ phân lớp hệ thống, luồng đăng ký + Coupon probe, cơ chế Sentinel 3 tầng, SQLite WAL và SSE realtime.
- **[Codebase Summary](./codebase-summary.md)** — Bản đồ toàn bộ module Python & Rust, phân quyền trách nhiệm và sơ đồ phụ thuộc.
- **[Code Standards](./code-standards.md)** — Quy chuẩn code Python/JS/Rust, quy tắc Settings Store bắt buộc, kiểm thử trong `test/` và quy trình GitNexus.

### Triển khai, Vận hành & Thanh toán
- **[Deployment Guide](./deployment-guide.md)** — Cài đặt Local, LAN, Docker, Multilogin, Gmail94, Proxy `{SID}` và đóng gói Windows `GSH.exe`.
- **[UPI Payment Runbook](./pay_upi_runbook.md)** — Hướng dẫn vận hành chuyên sâu cho luồng thanh toán UPI India.
- **[UPI QR API Reference](./upi_qr_api.md)** — Đặc tả REST/SSE endpoints của phân hệ UPI QR.

---

## Chỉ mục tài liệu

| Tài liệu | Nội dung chính | Đối tượng |
|---|---|---|
| **[rust-hybrid-core.md](./rust-hybrid-core.md)** | Lõi Rust `sentinel_vm.dll` + 10 crate PyO3 (`6.442` test cases) | Developers, Architects |
| **[project-overview-pdr.md](./project-overview-pdr.md)** | Yêu cầu sản phẩm, danh mục tính năng v3.0.0 | Product, Developers |
| **[system-architecture.md](./system-architecture.md)** | Kiến trúc phân tầng, sơ đồ luồng dữ liệu & bảo mật | Architects, Developers |
| **[codebase-summary.md](./codebase-summary.md)** | Bản đồ module gốc, `web/`, `db/`, `rust/`, `icloud_hme/` | Developers |
| **[code-standards.md](./code-standards.md)** | Chuẩn lập trình, Settings Store, quy tắc test & GitNexus | Developers |
| **[deployment-guide.md](./deployment-guide.md)** | Setup Local/Docker, build `GSH.exe`, xử lý sự cố | DevOps, Operators |
| **[project-roadmap.md](./project-roadmap.md)** | Lịch sử các bản phát hành & kế hoạch tiếp theo | Team, Planning |
| **[pay_upi_runbook.md](./pay_upi_runbook.md)** | Runbook vận hành thanh toán UPI | Payment Operators |
| **[upi_qr_api.md](./upi_qr_api.md)** | Tài liệu API `/api/upi/*` | Integration Engineers |

---

## Sơ đồ kiến trúc tóm tắt

```text
Frontend (Vanilla JS + SSE Realtime + Coupon Badge Filters)
    ↓ REST API (X-API-Token) + EventSource (/api/sse)
FastAPI Web Server (web/server.py)
    ├─ JobManager (Reg: Camoufox / Multilogin / Pure Request)
    ├─ SessionJobManager (Get Session + Coupon Probe)
    ├─ UpiJobManager (UPI QR PNG) & LinkJobManager (GoPay / Stripe URL)
    └─ iCloud HmeRunner & AutoReg
    ↓
Domain Layer (Python Async)  ◄══►  Native Rust Core
    ├─ signup.py · request_phase.py      ├─ sentinel_vm.dll (ctypes FFI, 1–3ms)
    ├─ browser_phase.py · mfa_phase.py   └─ 10 PyO3 Crates (rust/*-rs, Safe Rust)
    ├─ coupon_check.py · stripe_token.py      31 functions · 6,442/6,442 cases
    └─ mail_providers.py · payment_link.py
    ↓
Persistence Layer: SQLite WAL (runtime/data.db)
    └─ settings (Single Source of Truth) · jobs · job_logs · outlook_combos · session_results
```

---

## Liên kết nhanh trong dự án

- **README chính:** [`../README.md`](../README.md)
- **Quy tắc Agent & Dự án:** [`../AGENTS.md`](../AGENTS.md)
- **Bản đồ Rust PyO3:** [`../rust/PORT_MAP.md`](../rust/PORT_MAP.md)
- **Cấu hình mẫu:** [`../.env.example`](../.env.example)

---

**Cập nhật lần cuối:** 2026-11-27 | **Phiên bản:** 3.0.0
