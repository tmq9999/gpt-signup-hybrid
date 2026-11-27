## `sentinel-pow-rs` in Rust

![sentinel-pow-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `sentinel_pow.py` (Python) |
| Recorded cases matched | 749 / 749 |
| Speedup, call included | 5.2x (geometric mean) |
| Fallback to the original | 0.0% (0 of 749 cases) |
| Switched on | on |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `fnv1a_32` | 211 | 1.8 µs | 287 ns | 6.2x |
| `solve_pow` | 286 | 85.2 µs | 11.3 µs | 7.6x |
| `generate_requirements_token` | 252 | 31.8 µs | 11.0 µs | 2.9x |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
