# Gmail94 Mail Mode Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Thêm mail mode `Gmail94 (API)` vào GSH, preflight số dư theo wave worker, mua và persist email/order trước khi bắt đầu ChatGPT flow, rồi tái sử dụng order khi retry/restart.

**Architecture:** Một adapter độc lập bao quanh async SDK `gmail94`; Settings Store giữ API key; endpoint `/api/jobs` thực hiện preflight nhưng không mua; `JobManager` mua trong worker slot và persist order atomically trước proxy/browser/Pure Request. `run_signup` nhận provider override đã gắn order để không đưa API key vào `SignupRequest` hoặc log.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, SQLite, vanilla JavaScript, Gmail94 async Python SDK (`httpx`, `Decimal`).

**Spec:** `docs/superpowers/specs/2026-10-20-gmail94-mail-mode-design.md`

## Global Constraints

- Mode ID là `gmail94`, label là `Gmail94 (API)`, service slug cố định `chatgpt`.
- `gmail_advanced` và mọi mode hiện có phải giữ nguyên hành vi.
- `gmail94_count` là số nguyên trong `[1, 200]`; backend luôn validate lại.
- Preflight dùng `Decimal` và `workers_to_cover = min(gmail94_count, manager.max_concurrent)`; `manager.max_concurrent` là concurrency hiệu lực sau clamp Reg hiện có `[1, 5]`, không phải nhãn raw như `Multi (50)`.
- Preflight chỉ gọi profile/services; không gọi `create_otp_order`.
- Mua email sau khi worker đã nhận job nhưng trước `_begin_job_proxy()` và trước `run_signup()`.
- Chỉ được bắt đầu signup sau khi `email`, `mail_order_id`, `mail_service` đã commit vào SQLite.
- Không tự retry `create_otp_order`; lỗi mua hoặc trạng thái mua mơ hồ phải chặn auto-retry.
- Retry/restart có `mail_order_id` phải tái sử dụng order; queued chưa mua không phát sinh chi phí.
- Gmail94 API key hiển thị plaintext trong Settings nhưng phải nằm trong audit redaction và không xuất hiện trong log/exception/SSE.
- Settings Store key duy nhất là `mail_mode.gmail94_api_key`; không dùng `localStorage` hoặc file config.
- OTP timeout là `300` giây, poll interval là `5` giây theo giá trị caller truyền vào provider.
- SDK được cài editable từ `GMAIL94_SDK_PATH` hoặc fallback workspace `..\..\Gmail94` trên Windows / `../../Gmail94` trên POSIX; không copy source SDK và không hardcode đường dẫn máy cá nhân.
- Trước khi sửa mỗi symbol, chạy GitNexus upstream impact theo `AGENTS.md`; nếu risk HIGH/CRITICAL phải báo người dùng trước khi sửa. Trước commit chạy GitNexus detect changes.
- Không dùng `python -c`, `node -e`, `eval`; mọi check mới phải là file thật dưới `test/`.
- Root hiện không có Git metadata. Các bước commit chỉ chạy khi thực thi trong checkout Git hợp lệ; không giả lập hoặc báo đã commit nếu vẫn không có `.git`.

## Review Focus

- Process chết sau khi API đã tạo order nhưng trước SQLite commit: Gmail94 job `running` không có order phải phục hồi thành `error/needs manual retry`, không tự enqueue mua lại; Task 2 và Task 4 có test.
- API key bị xóa/đổi sau preflight nhưng trước khi worker chạy: job fail trước proxy/signup, thông báo không chứa token; Task 1 và Task 4 có test.
- `gmail94_count` hợp lệ nhưng raw UI mode là `Multi (50)`: preflight chỉ cover concurrency hiệu lực `5`; Task 5 có test.
- Service list thiếu `chatgpt`, giá `0`, hoặc balance bằng sát ngưỡng: từ chối service sai/giá không dương và chấp nhận `balance == required_balance`; Task 1 có test.
- SQLite có `mail_order_id` nhưng email vẫn là placeholder: không tạo order mới và chuyển lỗi cần phục hồi thủ công; Task 2 và Task 4 có test.

---

## File Map

**Create**

- `gmail94_integration.py` — boundary duy nhất với SDK: status/preflight/purchase/error mapping/provider OTP.
- `scripts/check_gmail94_sdk.py` — import/version smoke check dùng bởi setup/run, không nhận hoặc in API key.
- `test/test_gmail94_integration.py` — adapter/preflight/provider với fake SDK client.
- `test/test_gmail94_persistence.py` — migration, Settings Store, atomic attach và recovery safety.
- `test/test_gmail94_mail_mode.py` — registry, `SignupRequest`, provider override.
- `test/test_gmail94_job_lifecycle.py` — placeholder, purchase ordering, retry/cancel/restart behavior.
- `test/test_gmail94_api.py` — config/test/jobs API contract và preflight no-purchase.
- `test/check_gmail94_frontend.py` — static UI contract cho Settings và count mode.

**Modify**

- `setup.bat`, `setup.sh`, `run.bat` — resolve/install/check editable Gmail94 SDK.
- `db/schema.py` — schema version 12, hai cột Gmail94 và migration.
- `db/repositories.py` — Settings whitelist/validator/redaction, atomic order attach, safe recovery.
- `models.py` — cho phép `mail_provider="gmail94"`.
- `mail_providers.py` — factory Gmail94 provider.
- `signup.py` — optional injected mail provider, giữ factory cũ làm default.
- `web/mail_modes.py` — `input_kind` metadata và mode `gmail94`.
- `web/manager.py` — durable Gmail94 fields, placeholder creation, worker purchase gate và reuse.
- `web/server.py` — Gmail94 config/test endpoints và preflight trong `POST /api/jobs`.
- `web/static/index.html` — count input và Settings pane Gmail94.
- `web/static/app.js` — chuyển lines/count UI và payload `gmail94_count`.
- `web/static/settings_panel.js` — load/save/test Gmail94 plaintext key.
- `web/static/style.css` — layout/trạng thái Gmail94 dùng cùng visual language hiện có.

### Task 1: SDK Boundary, Safe Errors, and Editable Installation

**Files:**

- Create: `gmail94_integration.py`
- Create: `scripts/check_gmail94_sdk.py`
- Create: `test/test_gmail94_integration.py`
- Modify: `setup.bat`
- Modify: `setup.sh`
- Modify: `run.bat`

**Interfaces:**

- Produces: `GMAIL94_SERVICE: Final[str] = "chatgpt"`.
- Produces: `Gmail94Status(account_name: str, account_email: str, balance: Decimal, service_price: Decimal | None, service_available: bool)` with `to_api_dict()` returning decimal strings.
- Produces: `Gmail94Preflight(status: Gmail94Status, workers_to_cover: int, required_balance: Decimal)` with `to_api_dict()`.
- Produces: `Gmail94Purchase(email: str, order_id: str, service: str)`.
- Produces: `Gmail94IntegrationError(code: str, safe_message: str, details: dict[str, str | int] | None = None)` and `Gmail94PurchaseUncertainError`.
- Produces: `Gmail94Gateway(api_key: str, *, client_factory: Callable[[str], Gmail94Client] = Gmail94Client)` with `inspect() -> Gmail94Status`, `preflight(job_count: int, concurrency: int) -> Gmail94Preflight`, `purchase_email() -> Gmail94Purchase`, `wait_for_otp(order_id: str, timeout_seconds: float, poll_interval_seconds: float) -> OTPResult`.
- Produces: `Gmail94MailProvider(gateway: Gmail94Gateway, order_id: str, service: str = "chatgpt")` implementing the existing `MailProvider.poll_otp(...)` shape.

- [ ] **Step 1: Write adapter tests with a fake async-context-manager client**

In `test/test_gmail94_integration.py`, add script-style tests asserting:

```python
assert (await gateway.inspect()).service_available is True
assert fake.calls == ["get_profile", "list_services"]
assert (await gateway.preflight(job_count=9, concurrency=5)).required_balance == Decimal("5000")
assert exact_balance_preflight.required_balance == exact_balance_preflight.status.balance
```

Also assert missing `chatgpt`, `price <= 0`, invalid count/concurrency, insufficient balance, blank key, and token-shaped text in an SDK exception all become safe `Gmail94IntegrationError` values without leaking the token. Assert `purchase_email()` calls `create_otp_order` once and maps connection/timeout failure to `Gmail94PurchaseUncertainError` without retry.

For `Gmail94MailProvider`, assert a caller timeout/interval of `300.0/5.0` reaches the SDK unchanged and the returned value is the SDK result's `otp`.

- [ ] **Step 2: Run the adapter test and verify it fails before the module exists**

Run: `.venv\Scripts\python.exe test\test_gmail94_integration.py`

Expected: FAIL with import/module error for `gmail94_integration`.

- [ ] **Step 3: Implement the SDK adapter and provider**

Create the exact interfaces above. Each method must use `async with client_factory(api_key) as client`; `inspect()` calls only `get_profile()` and `list_services()`. Select service by exact slug `chatgpt`, require `price > 0`, and serialize `Decimal` as strings. `purchase_email()` calls `create_otp_order(service="chatgpt")` exactly once. `Gmail94MailProvider.poll_otp()` ignores `recipient/started_at`, passes caller timeout/interval to `wait_for_otp()`, and returns `OTPResult.otp`.

- [ ] **Step 4: Add portable editable-SDK setup and import check**

`setup.bat` and `setup.sh` resolve `GMAIL94_SDK_PATH` first, otherwise fallback to the project-relative Gmail94 repository; verify its `pyproject.toml`, run editable install with the selected venv, then run `scripts/check_gmail94_sdk.py`. `run.bat` runs the same check before launching and exits with instructions if import fails. The check script imports `gmail94`, validates that `Gmail94Client` is exported, and never reads credentials.

- [ ] **Step 5: Run tests and the non-network SDK smoke check**

Run:

```powershell
.venv\Scripts\python.exe test\test_gmail94_integration.py
.venv\Scripts\python.exe scripts\check_gmail94_sdk.py
```

Expected: both exit `0`; adapter test reports all cases PASS; smoke check reports import path/version without contacting Gmail94.

- [ ] **Step 6: Commit the SDK boundary checkpoint when Git is available**

```powershell
git add gmail94_integration.py scripts/check_gmail94_sdk.py test/test_gmail94_integration.py setup.bat setup.sh run.bat
git commit -m "feat: add Gmail94 SDK integration boundary"
```

### Task 2: Durable Settings and Order Persistence

**Files:**

- Modify: `db/schema.py:3-4,35-56,296-end`
- Modify: `db/repositories.py:57-92,288-315,1189-1564`
- Create: `test/test_gmail94_persistence.py`

**Interfaces:**

- Consumes: `Gmail94Purchase` fields from Task 1.
- Produces: Settings key `mail_mode.gmail94_api_key: str` with maximum length `512`; empty string is allowed to clear it.
- Produces: `JobRepository.attach_mail_order(job_id: str, *, email: str, order_id: str, service: str) -> None`.
- Produces: every job row has nullable `mail_order_id` and `mail_service`.
- Produces: `JobRepository.recover_interrupted()` returns queued recoverable jobs while converting `running + gmail94 + no order` into terminal `error` with a safe manual-review message.

- [ ] **Step 1: Write persistence tests against temporary SQLite files**

Test these exact cases:

- fresh schema version is `12` and contains both new columns;
- a minimal version-11 database migrates to 12 without losing its job row;
- Settings Store plaintext round-trip returns the exact key while audit payload stores `***`;
- non-string and length `513` API keys are rejected;
- `attach_mail_order()` changes all three values in one transaction and a missing job raises `RepositoryError`;
- `running gmail94 + order` recovers queued with order intact;
- `running gmail94 + NULL order` becomes error and is not returned for enqueue;
- `mail_order_id` with placeholder email is not cleared and is surfaced as inconsistent data for manager recovery.

- [ ] **Step 2: Run persistence tests and verify the pre-change failures**

Run: `.venv\Scripts\python.exe test\test_gmail94_persistence.py`

Expected: FAIL because schema version/columns/key/repository method do not exist.

- [ ] **Step 3: Add schema version 12 and idempotent migration path**

Set `CURRENT_VERSION = 12`; add `mail_order_id TEXT` and `mail_service TEXT` to latest `DDL_JOBS`; add migration 12 with two `ALTER TABLE jobs ADD COLUMN ...` statements. The engine already guarantees each numbered migration executes once, so do not add runtime schema probing outside the migration system.

- [ ] **Step 4: Add Settings Store validation and redaction**

Add `mail_mode.gmail94_api_key` to `_EXACT_KEYS` and `_SENSITIVE_KEYS`. In `_validate_type_constraint()`, accept only `str` with length `<= 512`; keep the stored/returned value plaintext while audit values stay redacted.

- [ ] **Step 5: Add atomic order attachment and safe recovery**

Implement `attach_mail_order()` as one parameterized `UPDATE` inside `get_connection()`, rejecting missing jobs and refusing to overwrite a different existing order. Extend `create()` and allowed update/read paths to carry the new fields. Change recovery so ambiguous `running` Gmail94 rows without an order are not auto-queued; rows with an order remain reusable.

- [ ] **Step 6: Run persistence tests**

Run: `.venv\Scripts\python.exe test\test_gmail94_persistence.py`

Expected: all migration, settings, atomicity and recovery cases PASS.

- [ ] **Step 7: Commit the persistence checkpoint when Git is available**

```powershell
git add db/schema.py db/repositories.py test/test_gmail94_persistence.py
git commit -m "feat: persist Gmail94 orders safely"
```

### Task 3: Mail Mode Registration and Provider Injection

**Files:**

- Modify: `models.py:51-64`
- Modify: `mail_providers.py:1239-1273`
- Modify: `signup.py:96-150,178-193`
- Modify: `web/mail_modes.py:38-46,225-233,287-325`
- Create: `test/test_gmail94_mail_mode.py`

**Interfaces:**

- Consumes: `Gmail94Gateway`, `Gmail94MailProvider` from Task 1.
- Produces: `MailModeSpec.input_kind: Literal["lines", "count"]`, serialized by `/api/mail-modes`.
- Produces: public `GMAIL94_MODE` with `id="gmail94"`, `input_kind="count"`, empty config schema, and request builder using the already-purchased email.
- Produces: `build_provider_gmail94(*, api_key: str, order_id: str, service: str = "chatgpt") -> Gmail94MailProvider`.
- Produces: `run_signup(..., mail_provider_override: MailProvider | None = None) -> SignupResult`; existing callers remain source-compatible.

- [ ] **Step 1: Write registry and provider-injection tests**

Assert `/api/mail-modes` serialization contains `gmail94/count` while `gmail_advanced/lines` is unchanged. Assert `SignupRequest(email="x@gmail.com", mail_provider="gmail94")` validates. Use a fake provider override and assert both `reg_mode="browser"` and `reg_mode="pure_request"` receive the purchased email without `_build_mail_provider()` being called.

- [ ] **Step 2: Run the mail-mode test and verify it fails**

Run: `.venv\Scripts\python.exe test\test_gmail94_mail_mode.py`

Expected: FAIL because `gmail94` is absent from the Pydantic pattern/registry and `run_signup` has no override parameter.

- [ ] **Step 3: Extend the model and registry without changing old mode behavior**

Add `gmail94` to the provider regex/description. Add `input_kind="lines"` to all existing specs and register `GMAIL94_MODE` publicly. Its builder returns `SignupRequest(email=parsed.email, mail_provider="gmail94", ...)`; Gmail94 placeholder creation will bypass `parse_line`, and worker execution will pass `ParsedLine(email=job.email, raw=job.combo)` after purchase.

- [ ] **Step 4: Add provider factory and optional override**

Implement `build_provider_gmail94()` using Task 1. In `run_signup`, select `mail_provider_override or _build_mail_provider(...)`. If `request.mail_provider == "gmail94"` arrives without an override, raise a safe configuration error before any registration network activity. Preserve Gmail Advanced `pre_check` exactly.

- [ ] **Step 5: Run mail-mode tests plus existing Gmail Advanced checks**

Run:

```powershell
.venv\Scripts\python.exe test\test_gmail94_mail_mode.py
.venv\Scripts\python.exe test\check_worker_otp_order.py
```

Expected: new test PASS; existing provider check PASS.

- [ ] **Step 6: Commit the mode/provider checkpoint when Git is available**

```powershell
git add models.py mail_providers.py signup.py web/mail_modes.py test/test_gmail94_mail_mode.py
git commit -m "feat: register Gmail94 mail provider"
```

### Task 4: Worker-Slot Purchase Gate and Retry Safety

**Files:**

- Modify: `web/manager.py:373-439,442-500,763-807,923-1021,1157-1243,1739-1820,2148-2230`
- Modify: `web/server.py:60-99` (inject SettingsRepository into the singleton manager)
- Create: `test/test_gmail94_job_lifecycle.py`

**Interfaces:**

- Consumes: Task 1 gateway/provider, Task 2 repository methods, Task 3 provider override.
- Produces: `Job.mail_order_id: str | None` and `Job.mail_service: str | None`, included in `to_dict()` and recovery.
- Produces: `JobManager(..., settings_repo: SettingsRepository | None = None, gmail94_gateway_factory: Callable[[str], Gmail94Gateway] = Gmail94Gateway)`.
- Produces: `JobManager.add_gmail94_jobs(count: int, *, default_password: str | None = None, reg_mode: str = "browser") -> list[Job]`.
- Produces: `JobManager._prepare_gmail94_job(job: Job, log) -> Gmail94MailProvider | None`.

- [ ] **Step 1: Write lifecycle tests with event-recording fakes**

Use a fake gateway, repository, proxy resolver and `run_signup` to assert:

```python
assert events == ["purchase", "persist", "proxy", "signup"]
assert signup_request.email == "bought@gmail.com"
assert signup_provider.order_id == "order-1"
```

Add cases for count `0/201/bool`, unique placeholder IDs, queued cancel with zero purchases, purchase failure with no proxy/signup, persistence failure with no proxy/signup and no auto-retry, stored-order retry/restart with zero purchases, order-with-placeholder inconsistency with zero purchases, and both Browser/Pure Request receiving the purchased email.

- [ ] **Step 2: Run lifecycle tests and verify they fail**

Run: `.venv\Scripts\python.exe test\test_gmail94_job_lifecycle.py`

Expected: FAIL because Gmail94 fields, placeholder creation and purchase gate do not exist.

- [ ] **Step 3: Extend the durable in-memory job model and singleton wiring**

Add the two fields to `Job`, serializers, constructor recovery branches and DB create payloads. Pass `settings_repo` from `on_startup()` through `get_manager()` into `JobManager`. Do not store API key on `Job`, in `combo`, or in any SSE payload.

- [ ] **Step 4: Implement placeholder creation**

`add_gmail94_jobs()` validates an actual `int` in `[1, 200]`, generates each `jid`, stores a unique placeholder such as `pending+<jid>@gmail94.invalid` and combo marker `gmail94:<jid>`, persists before adding to memory, then queues normally. Bypass line parsing/dedup because job IDs already make placeholders unique.

- [ ] **Step 5: Implement the purchase gate before proxy acquisition**

In `_run_job()`, after durable transition to `running` and before `_begin_job_proxy()`:

1. reload the DB row;
2. reuse persisted email/order when both are valid;
3. reject order-with-placeholder/missing-email as manual-recovery data;
4. otherwise read the current API key from Settings Store and call `purchase_email()` once;
5. retain the returned purchase in a transient `_pending_gmail94_purchase` until `attach_mail_order()` succeeds;
6. after commit, update memory/SSE and build the Gmail94 provider;
7. only then acquire proxy and call `run_signup(..., mail_provider_override=provider)`.

Use a `ParsedLine` constructed from the persisted purchased email for the Gmail94 request builder. Never include the API key in an error string.

- [ ] **Step 6: Block automatic repurchase while preserving explicit manual retry**

Set a transient suppression flag whenever a create-order attempt began but no order was durably stored. `_maybe_auto_retry()` must refuse those jobs. `retry_job()` remains an explicit user action: reuse `_pending_gmail94_purchase` in the same process if present; otherwise a no-order job may attempt one new purchase. Preserve `mail_order_id/mail_service` through normal status reset.

- [ ] **Step 7: Make shutdown/restart use Task 2 safe recovery semantics**

Ensure `shutdown()` invokes the updated recovery transition before cancelling workers. On startup, hydrate both Gmail94 fields; enqueue only rows returned as queued by `recover_interrupted()`. A running/no-order row must remain visible as error and require explicit retry.

- [ ] **Step 8: Run lifecycle and persistence tests**

Run:

```powershell
.venv\Scripts\python.exe test\test_gmail94_job_lifecycle.py
.venv\Scripts\python.exe test\test_gmail94_persistence.py
```

Expected: all ordering, no-repurchase, cancel and recovery cases PASS.

- [ ] **Step 9: Commit the lifecycle checkpoint when Git is available**

```powershell
git add web/manager.py web/server.py test/test_gmail94_job_lifecycle.py
git commit -m "feat: buy Gmail94 mail before signup flow"
```

### Task 5: Settings/Test API and Job Preflight

**Files:**

- Modify: `web/server.py:259-280,347-370,1242-1328,1985-2029`
- Create: `test/test_gmail94_api.py`

**Interfaces:**

- Consumes: `Gmail94Gateway.inspect/preflight`, `JobManager.add_gmail94_jobs`, Settings Store key.
- Produces: `SetGmail94ConfigRequest(api_key: str = Field(default="", max_length=512))`.
- Produces: `GET /api/gmail94/config`, `POST /api/gmail94/config`, `POST /api/gmail94/test`.
- Produces: `AddJobsRequest.combos: str = ""` and `gmail94_count: int | None = Field(default=None, ge=1, le=200)`.

- [ ] **Step 1: Write FastAPI contract tests with a fake gateway and manager**

Assert:

- config GET/POST returns the exact plaintext trimmed key plus `configured`;
- test endpoint returns account, decimal-string balance, `chatgpt` availability/price and calls no purchase method;
- Gmail94 `/api/jobs` uses `manager.max_concurrent`, then calls `add_gmail94_jobs()` only after successful preflight;
- `count=9`, effective concurrency `5`, price `1000` yields required balance string `5000`;
- count `0`, `201`, boolean/null, blank/invalid key, missing service and insufficient balance produce 4xx with zero created jobs;
- non-Gmail modes retain the existing combos path and worker config behavior.

- [ ] **Step 2: Run API tests and verify they fail**

Run: `.venv\Scripts\python.exe test\test_gmail94_api.py`

Expected: FAIL with missing routes/request fields.

- [ ] **Step 3: Add config and test endpoints**

GET reads Settings Store directly. POST trims outer whitespace and persists through `SettingsRepository.set()`. Test reads the stored key, calls `inspect()` only, returns normalized values, and maps safe integration errors to HTTP 400/401/402/503 without returning SDK payloads or tokens.

- [ ] **Step 4: Add Gmail94 preflight branch to `POST /api/jobs`**

Make `combos` optional only at schema level. For `gmail94`, require `gmail94_count`, read the API key, run `preflight(job_count=count, concurrency=manager.max_concurrent)`, then create placeholders. For every other mode, preserve current validation/build path. Include preflight data in the success response so UI can report balance coverage.

- [ ] **Step 5: Run API tests and existing config regression**

Run:

```powershell
.venv\Scripts\python.exe test\test_gmail94_api.py
.venv\Scripts\python.exe test\check_reg_max_concurrent_cap.py
```

Expected: both PASS; the cap test confirms Gmail94 accounting uses effective Reg concurrency.

- [ ] **Step 6: Commit the API checkpoint when Git is available**

```powershell
git add web/server.py test/test_gmail94_api.py
git commit -m "feat: add Gmail94 settings and preflight API"
```

### Task 6: Reg Count UI and Plaintext Gmail94 Settings

**Files:**

- Modify: `web/static/index.html:56-101,559-665`
- Modify: `web/static/app.js:129-200,373-385,585-627,882-1029`
- Modify: `web/static/settings_panel.js:44-99,276-378,415-497`
- Modify: `web/static/style.css`
- Create: `test/check_gmail94_frontend.py`

**Interfaces:**

- Consumes: Task 3 `input_kind`, Task 5 endpoints and `gmail94_count` request field.
- Produces: DOM IDs `gmail94-count-wrap`, `gmail94-count`, `settings-section-gmail94`, `gmail94-api-key`, `gmail94-save`, `gmail94-test`, `gmail94-status`, `gmail94-status-badge`.
- Produces: frontend functions `applyMailInputKind(spec)`, `readGmail94Count()`, `loadGmail94()`, `saveGmail94()`, `testGmail94()`.

- [ ] **Step 1: Write the frontend contract check**

In `test/check_gmail94_frontend.py`, assert the exact IDs/functions/endpoints exist, API key input is `type="text"` (not password), count input is `type="number" min="1" max="200" step="1"`, and app payload includes `gmail94_count` only for the Gmail94 mode. Assert no `localStorage` key containing `gmail94` is introduced.

- [ ] **Step 2: Run the frontend check and verify it fails**

Run: `.venv\Scripts\python.exe test\check_gmail94_frontend.py`

Expected: FAIL because the new controls/functions are absent.

- [ ] **Step 3: Add the Reg count control and mode switching**

Keep the existing textarea in the DOM so its draft survives mode switching. `applyMailInputKind()` hides the textarea and Clear Input for `count`, shows the count control, changes the counter to `<n> emails`, and restores the line UI unchanged for old modes. `readGmail94Count()` rejects non-integer/out-of-range values before the request.

- [ ] **Step 4: Build the mode-specific Run payload**

For Gmail94, do not require textarea content; send `combos: ""` and `gmail94_count`. For other modes, retain the exact existing combos requirement and worker config fields. Keep the current `/api/config` sync first so backend preflight sees the effective concurrency.

- [ ] **Step 5: Add the Gmail94 Settings sidebar pane**

Add a plaintext API key input and Save/Test buttons. `loadGmail94()` uses config GET; Save uses config POST. Test first saves the current input, then calls the test endpoint, rendering account, balance, availability and price with text-safe DOM APIs/escaping. Do not log the key to console.

- [ ] **Step 6: Render placeholder and purchased job labels**

If `job.mail_mode === "gmail94"` and `!job.mail_order_id`, display `Gmail94 slot N`; once order data arrives through SSE/refresh, display the purchased `job.email`. Existing job badges and other modes remain unchanged.

- [ ] **Step 7: Run frontend and syntax/regression checks**

Run:

```powershell
.venv\Scripts\python.exe test\check_gmail94_frontend.py
.venv\Scripts\python.exe test\syntax_check.py
```

Expected: both PASS.

- [ ] **Step 8: Perform a browser smoke test against the local app**

Use the project-required Playwright/browser tooling at `http://127.0.0.1:8083/`:

1. open Settings → Gmail94 and confirm full plaintext value round-trips;
2. intercept/mock config/test responses and confirm Test renders balance/price without any order request;
3. select Gmail94 in Reg and confirm textarea hides, count shows, values `0/201/1.5` are blocked;
4. enter `3`, click Run with mocked preflight, and confirm three placeholder jobs render;
5. switch back to Outlook and confirm the previous textarea draft is intact.

Expected: all five checks pass with no console error.

- [ ] **Step 9: Commit the UI checkpoint when Git is available**

```powershell
git add web/static/index.html web/static/app.js web/static/settings_panel.js web/static/style.css test/check_gmail94_frontend.py
git commit -m "feat: add Gmail94 count and settings UI"
```

### Task 7: Integrated Verification and Regression Gate

**Files:**

- Modify only if a failing verification exposes a scoped defect in files already listed above.

**Interfaces:**

- Consumes: all previous task interfaces.
- Produces: evidence that the complete Gmail94 path works with fakes and old modes remain intact.

- [ ] **Step 1: Run all Gmail94 checks in dependency order**

```powershell
.venv\Scripts\python.exe scripts\check_gmail94_sdk.py
.venv\Scripts\python.exe test\test_gmail94_integration.py
.venv\Scripts\python.exe test\test_gmail94_persistence.py
.venv\Scripts\python.exe test\test_gmail94_mail_mode.py
.venv\Scripts\python.exe test\test_gmail94_job_lifecycle.py
.venv\Scripts\python.exe test\test_gmail94_api.py
.venv\Scripts\python.exe test\check_gmail94_frontend.py
```

Expected: every command exits `0` and no test performs a paid/live order.

- [ ] **Step 2: Run focused legacy regressions**

```powershell
.venv\Scripts\python.exe test\check_worker_otp_order.py
.venv\Scripts\python.exe test\check_reg_max_concurrent_cap.py
.venv\Scripts\python.exe test\check_multi_100_200.py
.venv\Scripts\python.exe test\syntax_check.py
```

Expected: all PASS; `gmail_advanced`, Worker and concurrency mappings are unchanged.

- [ ] **Step 3: Verify no credential leakage or accidental SDK duplication**

Run repository searches for `mail_mode.gmail94_api_key`, `GMAIL94_SDK_PATH`, and direct `gmail94.com/api` URLs. Expected: API key appears only in Settings/adapter plumbing, is listed in `_SENSITIVE_KEYS`, and GSH contains no direct Gmail94 HTTP endpoint implementation.

- [ ] **Step 4: Run GitNexus change detection when available**

Confirm only the settings, jobs, mail-provider, signup, API, UI and setup flows listed in this plan are affected. If GitNexus reports HIGH/CRITICAL unexpected impact, stop and report before finalizing.

If verification exposes a defect, return to the owning task, add the failing case there, apply the minimal fix, rerun that task's checks, and amend that task's checkpoint. If verification is clean, Tasks 1–6 already contain all required commits.

