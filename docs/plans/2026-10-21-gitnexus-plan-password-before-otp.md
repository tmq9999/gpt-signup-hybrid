# GitNexus Engineering Plan — Password Before OTP

> Task: Bắt buộc đăng ký password thành công trước mọi OTP signup trong browser flow.
> Evidence verified at commit `3f82422f159a9bdc2cd117ab05ef6c0f7079014c`; `browser_phase.py` đang có thay đổi unstaged nên source hiện tại là bằng chứng chính.
> Plan được ghi bằng `apply_patch` theo chấp thuận của user vì GitNexus safe-writer không hỗ trợ Windows.

## Objective (§1)

Luồng signup mới duy nhất: `/create-account/password` → register `{username,password}` HTTP 200 → OTP send → `/email-verification` → OTP validate → `/about-you`.

## Current Behaviour (§2–3)

- `browser_phase.py:566-607` fallback `/email-verification` thành `otp` khi không tìm thấy nút password.
- `browser_phase.py:897-1120` poll/submit OTP mà không có credential gate.
- `browser_phase.py:1131-1145` thử set password sau OTP và không bắt buộc HTTP 200.
- `_register_with_password()` và `_handle_login_after_password()` không có caller trong luồng chạy.

## Findings (§4–5)

- GitNexus impact: `_drive_signup_flow` có 3 caller trực tiếp; `_detect_screen` có một caller trực tiếp.
- PDG chưa được index; ordering được xác minh trực tiếp từ source.
- Worktree có thay đổi liên quan navigation-abort và OTP-send-error; phải bảo toàn.

## Proposed Changes (§6)

- Viết lại `_register_with_password(...)->None`: mở password page, submit form thật, bắt POST `/api/accounts/user/register`, yêu cầu HTTP 200, validate `continue_url` đúng `https://auth.openai.com/api/accounts/email-otp/send`, không gửi OTP hai lần.
- Thêm state `signup_password_registered` trong `_drive_signup_flow`; direct OTP phải hoàn thành helper trước khi poll.
- Chặn OTP/About You khi chưa có password registration hoặc existing-account password login hợp lệ.
- Xóa set-password sau OTP, wrong-password one-time-code fallback, `_REGISTER_USER_JS` và dead helper chain.
- Thêm test hồi quy trong `test/`; không thêm Settings key.

## Implementation Sequence (§7)

### Task 1 — RED

- Tạo `test/test_browser_password_before_otp.py` chạy độc lập bằng `unittest`.
- Test: direct OTP phải register trước poll; register/continuation/send lỗi không poll; About You chưa credential phải fail; password login hợp lệ vẫn có thể sang OTP.
- Chạy `python test/test_browser_password_before_otp.py` và xác nhận fail vì behavior chưa có.

### Task 2 — GREEN

- Kích hoạt strict `_register_with_password` bằng native form + response capture.
- Guard `_drive_signup_flow` bằng state được set duy nhất sau register và OTP-send thành công.
- Password login sai phải raise, không chuyển one-time-code.
- Chạy lại test Task 1 đến khi pass.

### Task 3 — Cleanup + regression

- Xóa dead/post-OTP paths và cập nhật docstring.
- Cập nhật `test/test_browser_otp_send_error.py` để mô phỏng password registration thành công trước mail-provider error.
- Verify syntax, OTP errors, GPMLogin và GitNexus `detect_changes`.

## Test Strategy (§8)

- `python test/test_browser_password_before_otp.py`
- `python test/test_browser_otp_send_error.py`
- `python test/test_gpmlogin_browser_phase.py`
- `python test/check_browser_phase_syntax.py`
- `node .gitnexus/run.cjs detect-changes --scope all --repo .`

## Assumptions and Open Questions (§12)

- Native password form và response events là contract ưu tiên để frontend tự gắn Sentinel.
- Existing-account password login vẫn được hỗ trợ; wrong-password OTP fallback bị loại khỏi signup.
- Không còn open question chặn triển khai.

## Definition of Done (§13)

- Không poll/submit OTP hoặc vào About You trước register password HTTP 200 và OTP-send thành công đối với signup mới.
- Mọi lỗi register/continuation/send fail-fast, không success/password giả.
- Không còn set password sau OTP hoặc one-time-code fallback khi password sai.
- Các lệnh verify pass và final GitNexus change analysis không partial/truncated.
