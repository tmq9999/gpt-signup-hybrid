## `payment-link-rs` in Rust

![payment-link-rs report card](card.svg)

| | |
| --- | --- |
| Unit | `payment_link.py` (Python) |
| Recorded cases matched | 844 / 844 |
| Speedup, call included | 4.1x (geometric mean) |
| Fallback to the original | 0.0% (0 of 844 cases) |
| Switched on | on |

| Function | Cases | Original per call | Rust per call | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `replace_stripe_host` | 211 | 2.7 µs | 527 ns | 5.1x |
| `extract_cs_session_id` | 211 | 403 ns | 217 ns | 1.9x |
| `is_midtrans_url` | 211 | 2.5 µs | 423 ns | 5.9x |
| `summarize_stripe_error` | 211 | 2.0 µs | 415 ns | 4.9x |

Measured with `rust-anything report` on x86_64, 12 cores, Windows: `diff` replays every recorded case, `bench` times them on both sides as callers call them. Reproduce: `rust-anything diff` and `rust-anything bench` in the crate folder.
