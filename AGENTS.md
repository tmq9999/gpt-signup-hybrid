# AGENTS.md — gpt_signup_hybrid

Hướng dẫn cho coding agent (Kiro / Codex / Claude / khác) khi làm việc trong repo này.

## Ngôn ngữ + style

- Trả lời tiếng Việt, ngắn gọn, đi thẳng vấn đề.
- Không tổng kết dài dòng. Không tạo doc/markdown khi user không yêu cầu.

## File layout

- File test/debug → `test/`
- Tài liệu .md user yêu cầu → `docs/`
- Không tạo file tạm ngoài 2 chỗ trên.

## Verify / Debug / Run

- **Cấm** dùng inline `python3 -c "..."`, `node -e "..."`, `bash -c "..."`, `eval` để verify hay debug.
- Mọi check (syntax, import, smoke, repro bug) phải nằm trong file `.py`/`.js`/`.sh` thật ở `test/`.
- Đặt tên rõ ràng:
  - `test/syntax_check.py` — parse AST mọi file Python.
  - `test/check_<scope>.py` — check chức năng cụ thể.
  - `test/smoke_<scope>.py` — smoke test integration.
  - `test/test_<scope>.py` — unit test.
- Chỉ chạy file vừa viết: `python3 test/<file>.py`. Không chạy script ad-hoc rồi xóa.
- cấm chạy python -c mà hãy tạo file test mà chạy
## Code rules

- Kiến trúc tổng thể, không feature rời rạc. SOLID, DRY, Fail-Fast.
- Không hardcode default insecure (TLS verify off, CORS *, auth bypass) — phải opt-in qua flag/env.
- Không fallback che lỗi. Không code chết sau `return`/`raise`.
- Không viết test khi user không yêu cầu (trừ test verify ở mục trên).

## Quy ước

- User nói "tiếp tục" → làm tiếp theo best practice, không hỏi lại.
- Yêu cầu mơ hồ → dừng, hỏi rõ với options cụ thể.
- Thấy rủi ro hoặc cách tốt hơn → nói thẳng.

## Tool ưu tiên

- Tra docs → Context7 MCP
- Test web UI → Playwright MCP

## Settings Store (BẮT BUỘC)

Dự án dùng SQLite Settings Store (`SettingsRepository` trong `db/repositories.py`) làm single source of truth cho mọi runtime configuration. **KHÔNG được bỏ qua.**

- **Backend**: Đọc config từ DB tại startup (`apply_settings`), ghi qua write-through khi user thay đổi.
- **Frontend**: Dùng `Settings.get(key)` / `Settings.save(key, value, token)`. KHÔNG dùng `localStorage` cho config.
- **Thêm key mới**: Phải thêm vào `_EXACT_KEYS` + `_validate_type_constraint()` trước khi sử dụng.
- **Không file config riêng**: Không JSON/YAML config file — tất cả vào bảng `settings`.
- **Namespace**: `namespace.field` format (dot-separated lowercase). VD: `reg.headless`, `hotmail.concurrency`.

<!-- gitnexus:start -->
# GitNexus — Code Intelligence

This project is indexed by GitNexus as **gpt-signup-hybrid** (7671 symbols, 20851 relationships, 669 execution flows).

> Index stale? Run `node .gitnexus/run.cjs analyze --index-only` from the project root — it auto-selects an available runner. No `.gitnexus/run.cjs` yet? Bootstrap with `npx`, `bunx`, or `pnpm dlx` — e.g. `bunx gitnexus@latest analyze` (npm 11 npx crash; #1939).

## Always Do

- **MUST run impact before editing.** Use `impact({target: "symbolName", direction: "upstream"})` or `node .gitnexus/run.cjs impact "symbolName" --direction upstream --repo .`; report callers, processes, and risk. Never substitute grep for graph analysis.
- **MUST analyze graph changes before committing.** Use `detect_changes({scope: "all"})` (MCP) or `node .gitnexus/run.cjs detect-changes --scope all --repo .` (CLI fallback). `partial: true` or `truncated: true` is not a clean check — a zero means unseen, not unaffected; re-run it. For regression review: `detect_changes({scope: "compare", base_ref: "main"})` or `node .gitnexus/run.cjs detect-changes --scope compare --base-ref "main" --repo .`.
- MUST warn on HIGH/CRITICAL `risk` pre-edit; never use `riskSharedAxes` to waive a HIGH/CRITICAL `risk` warning. Compare File/symbol: MCP File omits axes; Graph-RAG expands File.
- **MUST treat `risk: UNKNOWN` as unresolved, not as low.** An empty caller set is not evidence the symbol is unused — it can also mean the callers are not resolvable by the index (plain-object property access, dynamic dispatch, cross-language calls). `impact` pairs `UNKNOWN` with a `riskNote` saying so. Confirm with a text search before treating the symbol as safe to change or delete; do not proceed on the strength of a zero.
- **MUST use `query({search_query: "concept"})` for concepts/flows, `context({name: "symbolName"})` for a named symbol, or `impact` for blast radius, on read-only callers, dependencies, imports, or execution flow.** Graph first; text search only for empty/`UNKNOWN`/literals.
- For security review, `explain({target: "fileOrSymbol"})` lists taint findings (source→sink flows; needs `analyze --pdg`).

## Never Do

- NEVER edit a function, class, or method before MCP/CLI impact analysis.
- NEVER ignore HIGH or CRITICAL risk warnings from impact analysis, and never read `UNKNOWN` as an all-clear — it means the walk could not answer, which is the one verdict that requires confirming by other means.
- NEVER rename symbols with find-and-replace — use `rename` which understands the call graph.
- NEVER commit before MCP/CLI graph change analysis.

## Resources

| Resource | Use for |
| --- | --- |
| `gitnexus://repo/gpt-signup-hybrid/context` | Codebase overview, check index freshness |
| `gitnexus://repo/gpt-signup-hybrid/clusters` | All functional areas |
| `gitnexus://repo/gpt-signup-hybrid/processes` | All execution flows |
| `gitnexus://repo/gpt-signup-hybrid/process/{name}` | Step-by-step execution trace |

## CLI

| Task | Read this skill file |
| --- | --- |
| Understand architecture / "How does X work?" | `.claude/skills/gitnexus-exploring/SKILL.md` |
| Blast radius / "What breaks if I change X?" | `.claude/skills/gitnexus-impact-analysis/SKILL.md` |
| Trace bugs / "Why is X failing?" | `.claude/skills/gitnexus-debugging/SKILL.md` |
| Rename / extract / split / refactor | `.claude/skills/gitnexus-refactoring/SKILL.md` |
| Tools, resources, schema reference | `.claude/skills/gitnexus-guide/SKILL.md` |
| Index, status, clean, wiki CLI commands | `.claude/skills/gitnexus-cli/SKILL.md` |

<!-- gitnexus:end -->
