## `mail-providers-rs` in Rust

![mail-providers-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `mail_providers.py` (Python) |
| Recorded cases matched | 479 / 479 |
| Speedup, call included | 2.6x (geometric mean) |
| Fallback to the original | 0.0% (0 of 479 cases) |
| Switched on | on |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `extract_otp` | 256 | 2.2 µs | 608 ns | 3.6x |
| `is_openai_sender` | 223 | 602 ns | 323 ns | 1.9x |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
