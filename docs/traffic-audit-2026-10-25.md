# Traffic Audit — code vs `Documents-Reverse-Engineer-OPENAI` (2026-10-25)

Nguồn đối chiếu: `Documents-Reverse-Engineer-OPENAI/docs/01_*`, `02_*` (Burp export 3,075 request, 23/10/2026).
Code đối chiếu: `request_phase.py`, `mfa_phase.py`, `sentinel_*.py` (đọc trực tiếp, không chạy).

## Phạm vi

| Hạng mục | Trạng thái |
|---|---|
| Phase 2: sentinel flow, user/register, email-otp, create_account | Đã đối chiếu |
| Phase 4: mfa/enroll, activate_enrollment | Đã đối chiếu |
| Phase 1 (unauth handoff), Phase 3 (bootstrap, WebSocket, WebRTC) | Chưa đối chiếu |
| `session_phase.py` (login lại), `browser_phase.py` | Chưa đối chiếu |
| User-Agent / Client Hints so với Chrome 155 trong traffic | Chưa đối chiếu |
| SheerID / Students 2026 | Code không implement (ngoài phạm vi dự án) |
| Stripe / UPI | Traffic này KHÔNG chứa luồng thanh toán → không thể xác minh bằng nguồn này |

## Khớp với traffic (quan sát từ code)

- 4 flow sentinel đúng tên: `username_password_create`, `email_otp_validate`, `oauth_create_account` (hằng số trong `request_phase.py`), `authorize_continue` (mặc định trong `sentinel_pow.py`/`sentinel_quickjs.py`).
- `Openai-Sentinel-So-Token` gửi cho `email-otp/validate` và `create_account`, đúng như traffic.
- Body `user/register`, `email-otp/validate`, `create_account` khớp.
- Đăng ký mới bỏ qua `authorize/continue`, chỉ GET `/create-account/password` — khớp ghi chú HAR trong code.
- MFA: body `enroll` = `{factor_type, source}`, `activate_enrollment` = `{factor_type, session_id, code, source}` — khớp traffic #0596/#0609.

## Lệch / rủi ro tiềm ẩn (chưa xác nhận bằng chạy thật)

| # | Mức | Vị trí | Mô tả |
|---|---|---|---|
| 1 | Trung bình | `request_phase._step_send_otp` | Coi `status != 200` là lỗi. Traffic #0146 trả `302` cho `GET email-otp/send`. Nhánh gọi trực tiếp tại ~dòng 1345 chấp nhận `(200, 302)`, hàm này thì không → hai nhánh không nhất quán; nếu client không tự follow redirect sẽ rơi vào fallback không cần thiết. |
| 2 | Thấp–TB | `_step_send_otp` fallback | `POST passwordless/send-otp` gửi không body và không `Openai-Sentinel-Token`. Traffic #0078 gửi body `{}` kèm sentinel flow `authorize_continue`. Fallback nhiều khả năng bị từ chối. |
| 3 | Thấp | `_step_register` / luồng đăng ký | Gọi `_get_sentinel_token` không truyền `worker` ở `_step_register` (~dòng 599), trong khi luồng chính có truyền. Không nhất quán, chưa rõ có ảnh hưởng. |
| 4 | Thấp | `mfa_phase._activate_enrollment` | Log in mã TOTP (`code=...`) ra log. Mã sống ngắn nhưng nên redact theo quy ước dự án. |
| 5 | Thông tin | MFA | Browser gọi thêm `POST mfa/factor_decision {entrypoint: post_totp}` (#0611) sau khi activate; code không gọi. Chưa có bằng chứng đây là điều kiện bắt buộc. |
| 6 | Thông tin | `.env` | Traffic xác nhận flow state machine phía server; `invalid_auth_step` / `409 invalid_state` code đã xử lý riêng — không phát hiện thiếu sót. |

## Việc nên làm tiếp

1. Đối chiếu `session_phase.py` (login lại) và UA/Client Hints với traffic.
2. Sửa #1 (chấp nhận 302) và quyết định bỏ hoặc làm đúng fallback #2 — cần chạy `impact` GitNexus trên `_step_send_otp` trước khi sửa (xem AGENTS.md).
3. Redact mã TOTP trong log (#4).
4. Tạo test `test/test_*` cho #1 trước khi sửa.
