## `oauth-rs` in Rust

![oauth-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `codex_auth/oauth.py` (Python) |
| Recorded cases matched | 447 / 447 |
| Speedup, call included | 1.2x slower (geometric mean) |
| Fallback to the original | 0.0% (0 of 447 cases) |
| Switched on | on |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `extract_account_id` | 211 | 471 ns | 249 ns | 1.9x |
| `build_auth_dot_json` | 236 | 752 ns | 2.0 µs | 2.6x slower |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
