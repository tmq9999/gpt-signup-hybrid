# Port `safe_email_slug` to Rust

`safe_email_slug` (`session_store.py:32`) took 36% of `python3 test/bench_app_hotpath.py`. Port it, and only it, in `src/port.rs` of this crate (D:\GeminiWorkspaceNew\GPT_Tool\gpt_signup_hybrid-3.0.0\gpt_signup_hybrid-3.0.0\rust\safe-email-slug-rs). The bindings, the recorded cases and `rust-anything.json` are generated: leave them as they are.

## Rules

- Match the original exactly on every recorded case in `cases.jsonl`: values, errors and their messages, edge cases (empty input, Unicode, large numbers). Read the original first; port its behavior, not a cleaner idea of it.
- No `unwrap`, `expect` or `panic!` outside tests; no `unsafe` without a `// SAFETY:` comment.
- Keep helpers private; only the unit's functions are `pub`.
- Never hard-code recorded outputs or weaken tests; gate checks both.

## Loop

```sh
rust-anything build .
rust-anything diff .     # every recorded case must match
rust-anything gate .     # fmt, clippy, tests, unsafe, API, diff
```

Done when `diff` matches every case and `gate` passes. Do not switch the port on; `rust-anything go` does that once both pass.
