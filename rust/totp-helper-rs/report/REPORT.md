## `totp-helper-rs` in Rust

![totp-helper-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `totp_helper.py` (Python) |
| Recorded cases matched | 991 / 991 |
| Speedup, call included | 1.8x (geometric mean) |
| Fallback to the original | 0.0% (0 of 991 cases) |
| Switched on | on |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `normalize_secret` | 223 | 951 ns | 1.5 µs | 1.6x slower |
| `generate_code` | 200 | 2.5 µs | 1.7 µs | 1.5x |
| `time_remaining` | 27 | 269 ns | 285 ns | 1.1x slower |
| `provisioning_uri` | 275 | 2.8 µs | 2.0 µs | 1.4x |
| `verify_code` | 266 | 85.8 µs | 4.9 µs | 17x |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
