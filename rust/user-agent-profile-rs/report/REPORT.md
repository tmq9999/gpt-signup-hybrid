## `user-agent-profile-rs` in Rust

![user-agent-profile-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `user_agent_profile.py` (Python) |
| Recorded cases matched | 908 / 908 |
| Speedup, call included | 1.1x slower (geometric mean) |
| Fallback to the original | 0.0% (0 of 908 cases) |
| Switched on | on |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `sec_ch_ua_for_impersonate` | 211 | 773 ns | 440 ns | 1.8x |
| `user_agent_for_impersonate` | 211 | 707 ns | 521 ns | 1.4x |
| `high_entropy_client_hints` | 1 | 312 ns | 1.0 µs | 3.3x slower |
| `common_chrome_headers` | 234 | 1.7 µs | 2.1 µs | 1.2x slower |
| `sentinel_navigator_payload` | 251 | 17.8 µs | 20.1 µs | 1.1x slower |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
