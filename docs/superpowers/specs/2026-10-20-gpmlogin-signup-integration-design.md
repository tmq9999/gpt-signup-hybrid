# GPMLogin Signup Integration — Design Specification

Date: 2026-10-20

## 1. Purpose

Add GPMLogin as an explicit anti-detect browser mode in the GSH signup tool. The integration uses the existing asynchronous SDK in `D:\GeminiWorkspaceNew\GPT_Tool\GPMLoginAPI`, creates one GPMLogin Chromium profile per signup job, attaches Playwright over CDP, and reuses the existing browser signup flow.

The operator configures the GPMLogin Local API port and destination profile group from the Settings tab. GPMLogin profiles are retained after a job finishes for later inspection or reuse, while their browser processes are always stopped when the job succeeds, fails, or is cancelled.

## 2. Confirmed Product Behavior

- The Reg Mode selector has three explicit choices:
  - `browser`: existing local Camoufox/Chromium anti-detect flow.
  - `gpmlogin`: new GPMLogin profile + Playwright CDP flow.
  - `pure_request`: existing HTTP-only flow.
- Each GPMLogin job creates a new Chromium profile.
- The profile name is the signup email.
- The profile is assigned to the group selected in Settings.
- The job's selected proxy is stored in the GPMLogin profile as `raw_proxy`; jobs with Proxy disabled create direct profiles.
- The GPMLogin browser is stopped on every terminal path, including cancellation.
- Created profiles are retained. The signup tool never automatically soft-deletes or hard-deletes production profiles.
- The GPMLogin profile ID is written to the job log as soon as creation succeeds.

## 3. Scope

### Included

- Install and consume the `gpmlogin-async` SDK from the local `GPMLoginAPI` project.
- Add the `gpmlogin` registration mode to backend validation, persisted UI selection, job creation, and signup routing.
- Add DB-backed GPMLogin port and group settings.
- Add a GPMLogin Settings pane with connection state, port input, group selector, refresh/test, and save actions.
- Add backend endpoints for configuration, connectivity testing, and group discovery.
- Create, start, attach, stop, and retain GPMLogin profiles with deterministic cleanup.
- Reuse the existing ChatGPT browser interaction, OTP, cookie handoff, inline 2FA, and HTTP phase logic.
- Add unit, frontend contract, and read-only live integration checks.

### Excluded

- Managing GPMLogin licenses or starting/installing the GPMLogin desktop application.
- CRUD UI for GPMLogin groups, proxies, extensions, or existing profiles.
- Reusing an existing GPMLogin profile for signup.
- Automatically deleting any profile created for a real job.
- Adding GPMLogin to Get Session, Get Link, UPI, or iCloud HME flows in this change.
- Changing Gmail94 purchase timing or mail-provider behavior.

## 4. Architecture Decision

The implementation uses the SDK as a standard Python dependency and adds an application-specific adapter in GSH.

```text
Settings UI
  -> GSH GPMLogin config/groups endpoints
     -> gpmlogin.GPMLoginClient

Reg Mode = gpmlogin
  -> signup.run_signup
     -> browser_phase.run_browser_phase
        -> GPMLoginSignupBrowser adapter
           -> create Chromium profile
           -> start profile
           -> Playwright connect_over_cdp
        -> shared browser signup flow
        -> cookie/2FA handoff
        -> stop GPM browser + disconnect Playwright
     -> existing HTTP phase
```

The GSH adapter owns application policy: profile naming, selected group, proxy mapping, headless arguments, cleanup, log messages, and error translation. The SDK remains generic and is not modified unless an SDK defect is discovered and separately proven by its own tests.

Direct HTTP calls from GSH to GPMLogin are intentionally avoided because they would duplicate the typed transport, response validation, redaction, and Playwright bridge already implemented by the SDK.

## 5. Dependency Installation

The GSH Python environment installs the SDK in editable mode from:

```text
D:\GeminiWorkspaceNew\GPT_Tool\GPMLoginAPI
```

Equivalent command:

```text
python -m pip install -e "D:\GeminiWorkspaceNew\GPT_Tool\GPMLoginAPI[playwright]"
```

GSH code imports `gpmlogin` normally and does not modify `sys.path` or embed the absolute SDK path in production modules. Windows setup tooling may detect the known sibling project and install it, but runtime behavior depends only on the installed package.

## 6. Settings Store

Two keys are added to the existing exact-key whitelist:

| Key | Type | Default | Rules |
|---|---|---:|---|
| `gpm.api_port` | integer | `9495` | Range `1..65535`; booleans rejected |
| `gpm.group_id` | string or null | `null` | Non-empty UUID-like identifier when set |

The Settings Store remains the single source of truth. No GPM configuration is stored in `localStorage`, JSON, YAML, or environment-only state.

`gpm.group_id` stores the immutable group ID rather than the display name. The current group name is resolved from GPMLogin whenever the Settings pane loads or refreshes.

## 7. Settings UI and Backend API

The Settings sidebar gains a `GPMLogin` item and pane containing:

- Numeric `API port` input, default `9495`.
- Connection badge: not tested, connected, or failed.
- `Group` select populated from the API port currently entered in the form.
- `Refresh/Test API` button that tests the unsaved port and reloads groups.
- `Save` button that validates connectivity and selected group before writing both settings atomically.
- A concise status line showing the connected GPMLogin sender/version and errors.

Application endpoints:

- `GET /api/gpmlogin/config`
  - Returns stored port, group ID, and the resolved group name when available.
- `POST /api/gpmlogin/test`
  - Accepts `{port, group_id?}`.
  - Performs read-only API calls and returns connection metadata plus available groups.
  - If `group_id` is supplied, confirms it still exists.
- `POST /api/gpmlogin/config`
  - Accepts `{port, group_id}`.
  - Tests the port and confirms the group before atomically writing `gpm.api_port` and `gpm.group_id`.

All endpoints use the existing API-token middleware. GPMLogin's Local API remains bound to loopback and requires no additional token according to its current contract.

## 8. Job Submission Preflight

When `reg_mode="gpmlogin"`, the add-jobs endpoint performs a read-only preflight before creating or queueing any job:

1. Load `gpm.api_port` and `gpm.group_id` from the Settings Store.
2. Reject the request if no group is configured.
3. Connect to GPMLogin at `127.0.0.1:<port>`.
4. Confirm the configured group still exists.
5. Return an actionable HTTP error without queueing jobs if any step fails.

For Gmail94 mode, this GPM preflight occurs before workers can purchase mail. The integration does not otherwise change the existing Gmail94 preflight, balance checks, or purchase lifecycle.

## 9. Per-Job Profile and Browser Lifecycle

The profile is created only after the job has a real signup email and immediately before browser phase execution.

Profile creation uses:

- `name`: signup email.
- `group_id`: configured `gpm.group_id`.
- `browser_type`: Chromium/Chrome.
- `os_type`: Windows.
- `raw_proxy`: the job proxy when enabled; omitted for direct jobs.
- `note`: `Created by GSH signup`.

Start options use the configured browser viewport. When Headless is enabled, the adapter supplies `--headless=new`; when disabled, no headless argument is added. Debug does not override the agreed GPM cleanup policy: the GPM browser is still stopped at the end of the job.

Lifecycle order:

1. Create exactly one profile and log its ID.
2. Start the profile exactly once.
3. Retry only the idempotent CDP connection to the returned websocket for a short bounded window while the process becomes ready.
4. Use the existing GPMLogin Playwright helper to connect.
5. Select the first persistent context and existing page, or create a page if necessary.
6. Execute the shared browser signup flow.
7. Collect cookies and inline 2FA result for the existing HTTP handoff.
8. Disconnect Playwright and call GPMLogin stop in `finally`.
9. Retain the profile regardless of success or failure.

Profile creation is never automatically retried because it is a mutation and a timeout could otherwise create duplicate profiles. A failed job can be manually retried as a new job/profile through the existing retry UI.

## 10. Browser Flow Refactoring

The existing Camoufox and Chromium runners duplicate the same page-driving sequence. That sequence is extracted into one internal function that accepts an already-open Playwright browser context:

- capture OAuth callback requests;
- open `chatgpt.com` and bootstrap the authorization URL;
- mark the OTP boundary;
- drive email verification and about-you steps;
- collect state, cookies, and inline 2FA results.

Camoufox, ordinary Chromium, and GPMLogin remain separate lifecycle adapters around this shared function. This prevents GPM behavior from forking the signup logic and ensures fixes to selectors, OTP handling, or callback capture apply to all browser modes.

The existing pre-OTP driver retry remains unchanged for local Camoufox/Chromium. GPMLogin does not enter that outer launch retry because its profile creation is non-idempotent; it uses only bounded CDP connection retries against the same started profile.

## 11. Error Model and Cleanup

An application-level `GPMLoginIntegrationError` carries a stable code and safe detail. Expected codes include:

- `not_configured`
- `connection_failed`
- `group_not_found`
- `profile_create_failed`
- `profile_start_failed`
- `cdp_connect_failed`

Messages include the API port and profile ID where useful, but never expose proxy credentials. SDK exceptions are translated once at the adapter/API boundary rather than scattered through the signup flow.

Cleanup rules:

- If profile creation succeeds, its ID is retained and logged even if all later steps fail.
- If start, CDP, signup, or cancellation fails, the adapter attempts `profiles.stop(profile_id)` in a shielded, bounded cleanup block.
- A cleanup failure is logged as a warning and does not replace the primary signup error.
- If the account was created successfully but stopping the browser fails, the job remains successful and includes a warning with the profile ID so the operator can stop it manually.
- No delete endpoint is called for a real job.

## 12. Data and Compatibility Changes

- `SignupRequest.reg_mode` accepts `browser`, `gpmlogin`, and `pure_request`.
- `reg_mode.current` validation accepts the same three values.
- The existing serialized job field continues to store the selected string; no new job-table column is required.
- Existing stored values and jobs remain valid.
- Default mode and current Camoufox/Chromium behavior remain unchanged.
- CLI accepts `--reg-mode gpmlogin`; the Settings Store remains the source of the GPM port and group.

## 13. Testing Strategy

### Unit and contract tests

- Settings whitelist and type/range validation for both new keys.
- `SignupRequest` and API payload validation for `gpmlogin` mode.
- GPM configuration save is atomic and rejects unreachable ports or missing groups.
- Group discovery maps IDs/names and handles pagination.
- Profile creation maps email, group, proxy, Windows, and Chromium correctly.
- Direct jobs omit `raw_proxy`.
- CDP readiness retries reuse the same profile/start result.
- Success, expected failure, unexpected failure, and cancellation all call stop exactly once.
- Profile creation is never retried automatically.
- Stop failure preserves the primary result and emits a warning.
- Shared browser flow produces the same handoff contract for Camoufox, Chromium, and GPM contexts.
- Frontend static/DOM checks cover the third Reg Mode, port input, groups selector, buttons, and DB-backed persistence calls.

All external GPMLogin and Playwright behavior is mocked in the default suite. Tests never contact ChatGPT or purchase email.

### Integration checks

- Read-only live check against the configured port lists groups and confirms the selected group.
- An opt-in lifecycle smoke test may create `GSH-SMOKE`, start it, attach to `about:blank`, stop it, and soft-delete only that test-owned profile.
- Hard delete is never used.
- The existing Camoufox smoke test and relevant signup tests run after the refactor.

## 14. Acceptance Criteria

The integration is complete when:

- `GPMLogin` appears as a Reg Mode and persists across reloads.
- Settings can test port `9495`, display the five currently available groups, save one group, and restore it by ID.
- A GPM job fails before queueing when the API is offline, the port is invalid, or the group no longer exists.
- A queued GPM job with a real email creates one profile in the selected group, applies the assigned proxy, starts it, and attaches through CDP.
- The existing browser signup function can run against that context and return the normal cookie/2FA handoff.
- Browser processes are stopped on success, failure, timeout, and cancellation while profiles remain in GPMLogin.
- No verification path buys email or deletes a real profile.
- New focused tests and the existing affected test suite pass.
- The web server restarts successfully and `http://127.0.0.1:8083/` serves the updated UI.

