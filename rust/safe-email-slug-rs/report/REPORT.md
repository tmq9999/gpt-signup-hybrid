## `safe-email-slug-rs` in Rust

![safe-email-slug-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `session_store.py` (Python) |
| Recorded cases matched | 218 / 218 |
| Speedup, call included | 3.5x (geometric mean) |
| Fallback to the original | 0.0% (0 of 218 cases) |
| Switched on | on |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `safe_email_slug` | 218 | 1.4 µs | 404 ns | 3.5x |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
