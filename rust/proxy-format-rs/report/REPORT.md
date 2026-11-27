## `proxy-format-rs` in Rust

![proxy-format-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `web/proxy_format.py` (Python) |
| Recorded cases matched | 905 / 905 |
| Speedup, call included | 1.4x slower (geometric mean) |
| Fallback to the original | 0.0% (0 of 905 cases) |
| Switched on | off |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `sanitize_proxy_text` | 223 | 266 ns | 311 ns | 1.2x slower |
| `gen_sid` | 15 | 7.0 µs | 20.3 µs | 2.9x slower |
| `has_template` | 223 | 253 ns | 251 ns | 1.0x |
| `materialize_proxy` | 233 | 959 ns | 1.0 µs | 1.1x slower |
| `mask_proxy` | 211 | 313 ns | 447 ns | 1.4x slower |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
