# GPMLogin Signup Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a DB-configured GPMLogin registration mode that creates one retained profile per signup job, drives the existing browser flow over CDP, and always stops the browser process.

**Architecture:** Install the existing `gpmlogin-async` SDK as a standard editable dependency and isolate GSH policy in `gpmlogin_integration.py`. Add Settings/API/UI surfaces for the Local API port and selected group, preflight GPM before queueing, and add a third lifecycle adapter around a shared browser-context signup function.

**Tech Stack:** Python 3.13, FastAPI, Pydantic, SQLite Settings Store, `gpmlogin-async`, Playwright async API, vanilla JavaScript, pytest.

**Spec:** `docs/superpowers/specs/2026-10-20-gpmlogin-signup-integration-design.md`

## Global Constraints

- Preserve existing `browser` and `pure_request` behavior and defaults.
- Settings Store is the only runtime configuration source for `gpm.api_port` and `gpm.group_id`.
- GPMLogin is local-only at `127.0.0.1`; never accept a remote base URL from the UI.
- Create one profile per job, never automatically retry profile creation, and never delete a real job profile.
- Always attempt to stop a created profile's browser on success, failure, timeout, or cancellation.
- Never expose proxy credentials in API errors or logs.
- Tests must not contact ChatGPT or buy email.
- All debug/verification Python code lives under `test/`; no inline `python -c` checks.

## Review Focus

- A boolean or out-of-range GPM port must be rejected instead of coercing to an integer; pinned in Task 1 settings tests.
- A saved group that disappears between UI load and Run must fail preflight before any job is queued; pinned in Task 3 API tests.
- A timeout after profile creation must not create a second profile and must still call stop exactly once; pinned in Task 4 lifecycle tests.
- Cancellation during CDP connect or signup must run shielded cleanup without swallowing `CancelledError`; pinned in Task 4 lifecycle tests.
- A cleanup failure after successful signup must emit a warning without converting the account result to failure; pinned in Task 5 browser integration tests.

---

### Task 1: Repository Baseline, SDK Dependency, and Settings Keys

**Files:**
- Modify: `.gitignore`
- Modify: `setup.bat`
- Modify: `run.bat`
- Create: `scripts/check_gpmlogin_sdk.py`
- Modify: `db/repositories.py:57-190`
- Create: `test/test_gpmlogin_settings.py`
- Create: `test/check_gpmlogin_sdk.py`

**Interfaces:**
- Consumes: `gpmlogin.GPMLoginClient`, `SettingsRepository.set/get/bulk_set`.
- Produces: validated `gpm.api_port: int` and `gpm.group_id: str | None`; reproducible SDK install/check in the active GSH venv.

- [ ] **Step 1: Initialize Git and create a safe baseline commit**

Run `git init`, set the default branch to `main`, confirm `.env`, `.venv`, `runtime`, databases, HAR files, credential files, generated artifacts, and the duplicated nested package are not unintentionally staged, then commit the existing source and approved spec/plan as `chore: establish project baseline`.

- [ ] **Step 2: Write failing settings tests**

Add tests named `test_gpm_settings_accept_valid_port_and_group`, `test_gpm_port_rejects_bool_and_out_of_range`, `test_gpm_group_accepts_none_or_non_empty_string`, and `test_gpm_group_rejects_empty_string`. Assert exact keys `gpm.api_port` and `gpm.group_id`.

- [ ] **Step 3: Run settings tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_settings.py -v`

Expected: FAIL because the GPM keys are not whitelisted.

- [ ] **Step 4: Add GPM Settings Store validation**

Modify `_EXACT_KEYS` and `_validate_type_constraint(key: str, value: Any) -> None` in `db/repositories.py`. Port accepts only non-boolean integers `1..65535`; group accepts `None` or a stripped non-empty string.

- [ ] **Step 5: Run settings tests and verify GREEN**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_settings.py -v`

Expected: PASS.

- [ ] **Step 6: Write failing SDK availability check**

Create `test/check_gpmlogin_sdk.py` that imports `GPMLoginClient`, `ProfileCreate`, `StartProfileOptions`, `BrowserType`, and `OSType`, then prints `GPMLOGIN_SDK_OK`. Run it before installation and confirm it fails in the active project venv.

- [ ] **Step 7: Install and wire the local SDK**

Install editable `D:\GeminiWorkspaceNew\GPT_Tool\GPMLoginAPI[playwright]` into the active project venv. Add `scripts/check_gpmlogin_sdk.py`, update `setup.bat` to resolve `GPMLOGIN_SDK_PATH` or the known sibling repository and install it, and update `run.bat` to fail fast when the SDK check fails.

- [ ] **Step 8: Run SDK and focused checks**

Run:

```powershell
.venv\Scripts\python.exe test\check_gpmlogin_sdk.py
.venv\Scripts\python.exe -m pytest test\test_gpmlogin_settings.py -v
```

Expected: SDK check prints `GPMLOGIN_SDK_OK`; tests PASS.

- [ ] **Step 9: Commit Task 1**

```powershell
git add .gitignore setup.bat run.bat scripts/check_gpmlogin_sdk.py db/repositories.py test/test_gpmlogin_settings.py test/check_gpmlogin_sdk.py
git commit -m "feat: add GPMLogin dependency and settings keys"
```

### Task 2: GPMLogin Application Adapter

**Files:**
- Create: `gpmlogin_integration.py`
- Create: `test/test_gpmlogin_integration.py`

**Interfaces:**
- Consumes: `GPMLoginClient`, `ProfileCreate`, `StartProfileOptions`, `BrowserType`, `OSType`.
- Produces:
  - `GPMLoginIntegrationError(code: str, message: str, profile_id: str | None = None)`
  - `GPMGroupInfo(id: str, name: str)`
  - `GPMConnectionStatus(port: int, sender: str | None, groups: tuple[GPMGroupInfo, ...])`
  - `async def inspect_gpmlogin(port: int, group_id: str | None = None) -> GPMConnectionStatus`
  - `@asynccontextmanager async def open_gpmlogin_signup_context(*, port: int, group_id: str, email: str, proxy: str | None, headless: bool, viewport: tuple[int, int], log: Callable[[str], None]) -> AsyncIterator[tuple[BrowserContext, str]]`

- [ ] **Step 1: Write failing inspection tests**

Add tests `test_inspect_lists_all_groups`, `test_inspect_rejects_missing_group`, and `test_inspect_translates_connection_error`. Use a fake client factory and assert codes `group_not_found` and `connection_failed`.

- [ ] **Step 2: Run inspection tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_integration.py -k inspect -v`

Expected: FAIL because `gpmlogin_integration` does not exist.

- [ ] **Step 3: Implement typed inspection and safe error translation**

Implement the public types and `inspect_gpmlogin`. Iterate all group pages, sort the returned display list by group name, retain the Local API sender/version when available, and never include raw proxy values in raised messages.

- [ ] **Step 4: Run inspection tests and verify GREEN**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_integration.py -k inspect -v`

Expected: PASS.

- [ ] **Step 5: Write failing profile lifecycle tests**

Add tests named `test_context_creates_profile_with_group_proxy_and_windows_chrome`, `test_context_omits_proxy_for_direct_job`, `test_context_uses_headless_new_only_when_enabled`, `test_context_retries_cdp_connect_without_recreating_profile`, `test_context_stops_once_after_body_error`, `test_context_stops_once_when_start_fails`, `test_context_cancellation_stops_once_and_reraises`, and `test_context_stop_failure_warns_without_replacing_body_result`.

- [ ] **Step 6: Run lifecycle tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_integration.py -k context -v`

Expected: FAIL because the context manager is not implemented.

- [ ] **Step 7: Implement the lifecycle context manager**

Create one `ProfileCreate(name=email, group_id=group_id, raw_proxy=proxy or None, browser_type=BrowserType.CHROME, os_type=OSType.WINDOWS, note="Created by GSH signup")`. Start once with viewport-derived `window_size`; add `--headless=new` only for headless mode. Retry `client.playwright.connect(start_result)` against the same result with bounded backoff. In `finally`, shield a bounded `profiles.stop(profile_id)` call and log cleanup failures.

- [ ] **Step 8: Run adapter tests and verify GREEN**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_integration.py -v`

Expected: PASS.

- [ ] **Step 9: Commit Task 2**

```powershell
git add gpmlogin_integration.py test/test_gpmlogin_integration.py
git commit -m "feat: add GPMLogin signup browser adapter"
```

### Task 3: GPMLogin Settings API and UI

**Files:**
- Modify: `web/server.py:1295-1400`
- Modify: `web/static/index.html:565-700`
- Modify: `web/static/settings_panel.js`
- Modify: `web/static/app.js:1059-1066`
- Modify: `web/static/style.css`
- Create: `test/test_gpmlogin_api.py`
- Create: `test/check_gpmlogin_frontend.py`

**Interfaces:**
- Consumes: `inspect_gpmlogin`, `SettingsRepository.bulk_set`, `gpm.api_port`, `gpm.group_id`.
- Produces:
  - `GET /api/gpmlogin/config`
  - `POST /api/gpmlogin/test` with `{port: int, group_id: str | null}`
  - `POST /api/gpmlogin/config` with `{port: int, group_id: str}`
  - Settings pane controls `gpm-api-port`, `gpm-group-id`, `gpm-test`, `gpm-save`, and `gpm-status`.

- [ ] **Step 1: Write failing API tests**

Add tests `test_get_config_uses_defaults_when_unset`, `test_test_endpoint_returns_groups_without_writing`, `test_save_validates_then_bulk_writes`, `test_save_rejects_missing_group_without_writing`, and `test_unreachable_port_returns_503`. Patch only the adapter boundary, not HTTP internals.

- [ ] **Step 2: Run API tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_api.py -v`

Expected: FAIL with missing routes.

- [ ] **Step 3: Implement GPMLogin API routes**

Add strict Pydantic request models and the three routes. Use port `9495` when unset, resolve group names read-only, map `not_configured/group_not_found` to 422 and `connection_failed` to 503, and call `bulk_set` only after successful validation.

- [ ] **Step 4: Run API tests and verify GREEN**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_api.py -v`

Expected: PASS.

- [ ] **Step 5: Write failing frontend contract check**

Create `test/check_gpmlogin_frontend.py` to assert the Settings sidebar/pane IDs, port/group controls, API route strings, DB-backed save behavior, and `<option value="gpmlogin">GPMLogin (anti-detect)</option>`.

- [ ] **Step 6: Run frontend check and verify RED**

Run: `.venv\Scripts\python.exe test\check_gpmlogin_frontend.py`

Expected: FAIL because the markup and handlers do not exist.

- [ ] **Step 7: Implement Settings pane and Reg Mode option**

Add the GPMLogin pane following the Gmail94/Telegram patterns. Loading uses stored config, Test/Refresh sends the unsaved port and repopulates groups while preserving the selected ID, and Save validates then persists through `/api/gpmlogin/config`. Extend Reg Mode restore validation to include `gpmlogin`.

- [ ] **Step 8: Run frontend and API checks**

Run:

```powershell
.venv\Scripts\python.exe test\check_gpmlogin_frontend.py
.venv\Scripts\python.exe -m pytest test\test_gpmlogin_api.py -v
```

Expected: both PASS.

- [ ] **Step 9: Commit Task 3**

```powershell
git add web/server.py web/static/index.html web/static/settings_panel.js web/static/app.js web/static/style.css test/test_gpmlogin_api.py test/check_gpmlogin_frontend.py
git commit -m "feat: add GPMLogin settings API and UI"
```

### Task 4: Job Mode Validation and Submission Preflight

**Files:**
- Modify: `models.py:13-40`
- Modify: `db/repositories.py:104-120`
- Modify: `web/server.py:266-406`
- Modify: `web/manager.py:374-405,1887-1955`
- Create: `test/test_gpmlogin_job_routing.py`

**Interfaces:**
- Consumes: `inspect_gpmlogin`, `SettingsRepository`, existing `Job.reg_mode` and `SignupRequest`.
- Produces: accepted mode `gpmlogin`; per-job `SignupRequest.gpm_api_port` and `SignupRequest.gpm_group_id`; preflight before queueing.

- [ ] **Step 1: Write failing mode and preflight tests**

Add tests `test_signup_request_accepts_gpmlogin`, `test_reg_mode_setting_accepts_gpmlogin`, `test_add_jobs_gpmlogin_preflights_before_manager`, `test_gpmlogin_preflight_failure_queues_nothing`, `test_gmail94_gpmlogin_preflight_happens_before_worker_purchase`, and `test_manager_injects_current_gpm_config_into_request`.

- [ ] **Step 2: Run routing tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_job_routing.py -v`

Expected: FAIL because `gpmlogin` is rejected and no preflight exists.

- [ ] **Step 3: Extend request and persisted mode validation**

Update `SignupRequest.reg_mode` pattern and description. Add optional validated fields `gpm_api_port: int | None` and `gpm_group_id: str | None`. Extend `reg_mode.current` validation to exactly `browser`, `gpmlogin`, and `pure_request`.

- [ ] **Step 4: Add submission preflight**

In `POST /api/jobs`, if mode is `gpmlogin`, load the two settings and await `inspect_gpmlogin(port, group_id)` before Gmail94 preflight or `manager.add_jobs`. Reject missing group with 422 and unavailable GPM with 503.

- [ ] **Step 5: Inject current config into the job request**

In `SignupManager._run_job`, after the mail-mode builder returns a request, set `gpm_api_port` and `gpm_group_id` from `self._settings_repo` only for GPM jobs. Fail before `run_signup` if either is missing.

- [ ] **Step 6: Run routing tests and verify GREEN**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_job_routing.py test\test_gmail94_api.py test\test_gmail94_job_lifecycle.py -v`

Expected: PASS.

- [ ] **Step 7: Commit Task 4**

```powershell
git add models.py db/repositories.py web/server.py web/manager.py test/test_gpmlogin_job_routing.py
git commit -m "feat: route signup jobs through GPMLogin mode"
```

### Task 5: Shared Browser Flow and GPMLogin Runner

**Files:**
- Modify: `browser_phase.py:1714-2076`
- Modify: `signup.py:147-275`
- Create: `test/test_gpmlogin_browser_phase.py`
- Modify: affected existing browser-phase tests under `test/`

**Interfaces:**
- Consumes: `open_gpmlogin_signup_context`, `SignupRequest.gpm_api_port`, `SignupRequest.gpm_group_id`.
- Produces: `_drive_signup_in_context(...) -> tuple[str, float, str, list[dict[str, Any]]]`; GPM runner returning the existing `BrowserHandoff` contract.

- [ ] **Step 1: Write failing shared-flow and dispatch tests**

Add tests `test_gpmlogin_mode_dispatches_to_gpm_context`, `test_gpmlogin_runner_passes_email_proxy_group_port_headless_and_viewport`, `test_gpmlogin_success_returns_standard_handoff`, `test_gpmlogin_does_not_enter_non_idempotent_launch_retry`, `test_cleanup_warning_does_not_replace_success`, and `test_existing_browser_mode_still_selects_camoufox_or_chromium`.

- [ ] **Step 2: Run browser integration tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_browser_phase.py -v`

Expected: FAIL because browser phase has no GPM runner.

- [ ] **Step 3: Extract the shared context-driving function**

Move callback capture, page selection, ChatGPT bootstrap, OTP boundary, `_drive_signup_flow`, state extraction, cookie collection, and inline 2FA into `_drive_signup_in_context`. Keep output and log text compatible with the current runners.

- [ ] **Step 4: Rewire existing Camoufox and Chromium runners**

Make both lifecycle runners call `_drive_signup_in_context` and retain their current cleanup, retry, HAR, profile, debug, and error behavior.

- [ ] **Step 5: Add the GPMLogin runner**

Validate required request config, enter `open_gpmlogin_signup_context`, call `_drive_signup_in_context`, and return the same tuple. Select one attempt for `gpmlogin`; retain `_LAUNCH_RETRY_MAX` only for local browser mode.

- [ ] **Step 6: Run focused browser tests and verify GREEN**

Run: `.venv\Scripts\python.exe -m pytest test\test_gpmlogin_browser_phase.py -v`

Expected: PASS.

- [ ] **Step 7: Run affected existing browser/signup tests**

Run: `.venv\Scripts\python.exe -m pytest test -k "browser or signup or otp or gmail94" -v`

Expected: PASS; report every unrelated pre-existing failure by name.

- [ ] **Step 8: Commit Task 5**

```powershell
git add browser_phase.py signup.py test/test_gpmlogin_browser_phase.py test
git commit -m "feat: drive signup through GPMLogin CDP"
```

### Task 6: Live Read-Only Verification, Full Suite, and Runtime Restart

**Files:**
- Create: `test/check_gpmlogin_live.py`
- Modify: `README.md`

**Interfaces:**
- Consumes: configured Local API port and group, completed GPM integration.
- Produces: read-only live evidence and operator documentation.

- [ ] **Step 1: Add a read-only live check**

Create `test/check_gpmlogin_live.py` that reads `gpm.api_port` and `gpm.group_id` from the runtime Settings Store, calls `inspect_gpmlogin`, confirms the selected group exists, prints sender/group count, and performs no profile mutation.

- [ ] **Step 2: Document operator setup and lifecycle**

Add a concise README section covering: start GPMLogin desktop, configure port/group in Settings, choose `GPMLogin (anti-detect)`, profile retention, browser stop behavior, and failure messages.

- [ ] **Step 3: Run static, unit, and SDK suites**

Run:

```powershell
.venv\Scripts\python.exe test\syntax_check.py
.venv\Scripts\python.exe -m pytest test -v
D:\GeminiWorkspaceNew\GPT_Tool\GPMLoginAPI\.venv\Scripts\python.exe -m pytest D:\GeminiWorkspaceNew\GPT_Tool\GPMLoginAPI\tests -v
```

Expected: zero failures, or a precise list of pre-existing unrelated failures.

- [ ] **Step 4: Run live read-only GPM check**

Run: `.venv\Scripts\python.exe test\check_gpmlogin_live.py`

Expected: prints a successful connection and selected group; does not create/start/delete a profile.

- [ ] **Step 5: Restart the web server safely**

Stop only the process listening on `127.0.0.1:8083`, start the application with the project's active `.venv` in a hidden window, and retain stdout/stderr logs under `runtime/`.

- [ ] **Step 6: Verify the running application**

Verify `GET http://127.0.0.1:8083/` returns 200, `GET /api/gpmlogin/config` returns the stored configuration, `POST /api/gpmlogin/test` returns groups, and the browser UI shows the GPM Settings pane and new Reg Mode. Do not submit a signup job.

- [ ] **Step 7: Inspect final changes and commit**

Run `git status --short`, `git diff --check`, and review the branch diff. Commit as:

```powershell
git add README.md test/check_gpmlogin_live.py
git commit -m "docs: document and verify GPMLogin signup mode"
```

