## `stripe-token-rs` in Rust

![stripe-token-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `stripe_token.py` (Python) |
| Recorded cases matched | 690 / 690 |
| Speedup, call included | 4.2x (geometric mean) |
| Fallback to the original | 0.0% (0 of 690 cases) |
| Switched on | on |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `caesar_shift` | 232 | 1.4 µs | 390 ns | 3.5x |
| `stripe_encode` | 223 | 1.8 µs | 541 ns | 3.2x |
| `compute_js_checksum` | 235 | 6.5 µs | 990 ns | 6.6x |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
