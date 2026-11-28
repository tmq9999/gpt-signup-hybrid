# gpt_signup_hybrid Documentation (v3.1.0)

Bộ tài liệu kỹ thuật và vận hành chính thức cho **gpt_signup_hybrid (GSH v3.1.0)** — nền tảng tự động hoá vòng đời tài khoản ChatGPT kết hợp Python 3.13, lõi Safe Rust (`sentinel_vm.dll` + 10 crate PyO3), Unified UPI AutoPay ₹0 Engine và Docker Desktop Multi-Stage.

---

## Điều hướng nhanh

### Tổng quan sản phẩm & Yêu cầu (PDR)
- **[Project Overview & PDR](./project-overview-pdr.md)** — Danh mục tính năng cốt lõi v3.1.0, luồng đăng ký chuẩn, kiểm tra Coupon 0đ, UPI AutoPay ₹0 + Telegram 2-Stage và chỉ tiêu hiệu năng.
- **[Project Roadmap](./project-roadmap.md)** — Lịch sử phát triển từ v1.0.0 → v3.1.0 (Hybrid Rust Core, Unified UPI Engine, Warm Chromium Pool, SQLite UPI Recovery, Docker Desktop) và lộ trình tiếp theo.

### Kiến trúc & Phát triển mã nguồn
- **[System Architecture](./system-architecture.md)** — Sơ đồ phân tầng Mermaid, luồng đăng ký + Coupon probe, luồng UPI song song + Sticky HTTP/2, lược đồ SQLite WAL và SSE realtime.
- **[Hybrid Rust Core](./rust-hybrid-core.md)** — Đặc tả `sentinel_vm.dll` (in-process VM) và 10 crate PyO3 Safe Rust (`rust-anything`), kết quả benchmark và cách biên dịch.
- **[Codebase Summary](./codebase-summary.md)** — Bản đồ toàn bộ module Python (`upi_protocol.py`, `upi_browser_assist.py`, `upi_verify.py`, ...), `web/`, `db/` và `rust/`.
- **[Code Standards](./code-standards.md)** — Quy chuẩn code Python/JS/Rust, quy tắc Settings Store bắt buộc, kiểm thử trong `test/` và quy trình GitNexus.

### Triển khai, Vận hành & Thanh toán
- **[Deployment Guide](./deployment-guide.md)** — Hướng dẫn cài đặt thủ công từng bước, cài nhanh từ Release, cấu hình Proxy (`{SID}`, NovProxy sticky `-sid-`), Docker Desktop và đóng gói `GSH.exe`.
- **[UPI Payment Runbook](./pay_upi_runbook.md)** — Hướng dẫn vận hành chuyên sâu cho Unified UPI Protocol (`upi_protocol.py`), `pay_upi_http.py` và `record_pay_upi.py`.
- **[UPI QR API Reference](./upi_qr_api.md)** — Đặc tả REST/SSE endpoints `/api/upi/*` trên Web Server chính và server độc lập `test/upi_qr_api_server.py`.

---

## Chỉ mục tài liệu

| Tài liệu | Nội dung chính | Đối tượng |
|---|---|---|
| **[project-overview-pdr.md](./project-overview-pdr.md)** | Yêu cầu sản phẩm, danh mục tính năng & chỉ số hiệu năng v3.1.0 | Product, Developers |
| **[system-architecture.md](./system-architecture.md)** | Kiến trúc phân tầng, sơ đồ Mermaid luồng dữ liệu & SQLite schema | Architects, Developers |
| **[rust-hybrid-core.md](./rust-hybrid-core.md)** | Lõi Rust `sentinel_vm.dll` + 10 crate PyO3 (`6.442` test cases) | Developers, Architects |
| **[codebase-summary.md](./codebase-summary.md)** | Bản đồ module gốc, `upi_*`, `web/`, `db/`, `rust/`, `icloud_hme/` | Developers |
| **[code-standards.md](./code-standards.md)** | Chuẩn lập trình, Settings Store, quy tắc test & GitNexus | Developers |
| **[deployment-guide.md](./deployment-guide.md)** | Setup thủ công, Docker Desktop, Proxy pool, build `GSH.exe` | DevOps, Operators |
| **[pay_upi_runbook.md](./pay_upi_runbook.md)** | Runbook vận hành UPI AutoPay ₹0, Sticky SID & xử lý sự cố | Payment Operators |
| **[upi_qr_api.md](./upi_qr_api.md)** | Tài liệu API `/api/upi/*` (REST + SSE + Telegram) & Local API | Integration Engineers |
| **[project-roadmap.md](./project-roadmap.md)** | Lịch sử các bản phát hành tới v3.1.0 & kế hoạch mở rộng | Team, Planning |

---

## Sơ đồ kiến trúc tổng quan (v3.1.0)

```mermaid
flowchart TB
    UI["Web UI (Vanilla JS + SSE Realtime + Coupon Badges + Live QR Poll)"]
    API["FastAPI Server (web/server.py) + 5 Job Managers"]
    PyDomain["Python 3.13 Async Layer (signup, upi_protocol, upi_browser_assist, coupon_check)"]
    RustLayer["Native Rust Core (sentinel_vm.dll FFI + 10 PyO3 Crates)"]
    DB[("SQLite WAL (runtime/data.db: settings, jobs, job_logs, session_results)")]

    UI -->|"REST /api/* + SSE"| API
    API --> PyDomain
    PyDomain <--> RustLayer
    API & PyDomain --> DB
```

---

## Liên kết nhanh trong dự án

- **README chính:** [`../README.md`](../README.md)
- **Quy tắc Agent & Dự án:** [`../AGENTS.md`](../AGENTS.md)
- **Bản đồ Rust PyO3:** [`../rust/PORT_MAP.md`](../rust/PORT_MAP.md)
- **Cấu hình mẫu:** [`../.env.example`](../.env.example) · [`../.env.docker.example`](../.env.docker.example)
- **Docker Compose:** [`../docker-compose.yml`](../docker-compose.yml) · [`../Dockerfile`](../Dockerfile)

---

**Cập nhật lần cuối:** 2026-11-28 | **Phiên bản:** 3.1.0
