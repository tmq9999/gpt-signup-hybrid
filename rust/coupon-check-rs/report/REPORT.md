## `coupon-check-rs` in Rust

![coupon-check-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `coupon_check.py` (Python) |
| Recorded cases matched | 211 / 211 |
| Speedup, call included | 1.0x (geometric mean) |
| Fallback to the original | 0.0% (0 of 211 cases) |
| Switched on | on |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `build_coupon_badges` | 211 | 750 ns | 733 ns | 1.0x |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
