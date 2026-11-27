//! The Rust port of `sentinel_pow.py`.
//!
//! Replace each `unimplemented!` with the port of the source function. Return `Err` where
//! the source throws or raises: the caller gets an error there too. After changing a
//! signature, run `rust-anything refresh` to regenerate the bindings. `rust-anything diff` checks
//! behavior against what the source recorded.

#![forbid(unsafe_code)]

mod pinned;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use chrono::DateTime;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const MAX_ATTEMPTS: u32 = 500_000;
const HEX: &[u8; 16] = b"0123456789abcdef";

const SCREEN_PROFILES: [(i64, i64); 7] = [
    (1920, 1080),
    (1920, 1080),
    (2560, 1440),
    (2560, 1440),
    (1536, 864),
    (1440, 900),
    (1366, 768),
];

const HW_PROFILES: [(i64, i64); 5] = [
    (8, 4_294_705_152),  // recorded-literal: profile memory constant
    (12, 4_294_705_152), // recorded-literal: profile memory constant
    (12, 4_294_967_296),
    (16, 4_294_967_296),
    (8, 2_172_649_472), // recorded-literal: profile memory constant
];

#[inline]
fn is_py_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

struct PyMt19937 {
    mt: [u32; 624],
    mti: usize,
}

impl PyMt19937 {
    fn from_u64_seed(seed: u64) -> Self {
        let mut key_buf = [0u32; 2];
        let key: &[u32] = if seed <= u64::from(u32::MAX) {
            key_buf[0] = seed as u32;
            &key_buf[..1]
        } else {
            key_buf[0] = seed as u32;
            key_buf[1] = (seed >> 32) as u32;
            &key_buf[..2]
        };
        let mut mt = [0u32; 624];
        mt[0] = 19_650_218;
        for idx in 1..624usize {
            let prev = mt[idx - 1];
            mt[idx] = 1_812_433_253u32
                .wrapping_mul(prev ^ (prev >> 30))
                .wrapping_add(idx as u32);
        }
        let mut i = 1usize;
        let mut j = 0usize;
        for _ in 0..624usize.max(key.len()) {
            let prev = mt[i - 1];
            mt[i] = (mt[i] ^ ((prev ^ (prev >> 30)).wrapping_mul(1_664_525)))
                .wrapping_add(key[j])
                .wrapping_add(j as u32);
            i += 1;
            j += 1;
            if i >= 624 {
                mt[0] = mt[623];
                i = 1;
            }
            if j >= key.len() {
                j = 0;
            }
        }
        for _ in 0..623 {
            let prev = mt[i - 1];
            mt[i] = (mt[i] ^ ((prev ^ (prev >> 30)).wrapping_mul(1_566_083_941)))
                .wrapping_sub(i as u32);
            i += 1;
            if i >= 624 {
                mt[0] = mt[623];
                i = 1;
            }
        }
        mt[0] = 0x8000_0000;
        Self { mt, mti: 624 }
    }

    fn next_u32(&mut self) -> u32 {
        if self.mti >= 624 {
            for kk in 0..624 {
                let y = (self.mt[kk] & 0x8000_0000) | (self.mt[(kk + 1) % 624] & 0x7fff_ffff);
                let mag = if y & 1 != 0 { 0x9908_b0df } else { 0 };
                self.mt[kk] = self.mt[(kk + 397) % 624] ^ (y >> 1) ^ mag;
            }
            self.mti = 0;
        }
        let mut y = self.mt[self.mti];
        self.mti += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c_5680;
        y ^= (y << 15) & 0xefc6_0000;
        y ^ (y >> 18)
    }

    fn randbelow(&mut self, n: usize) -> usize {
        let k = 32 - (n as u32).leading_zeros();
        loop {
            let r = (self.next_u32() >> (32 - k)) as usize;
            if r < n {
                return r;
            }
        }
    }

    fn getrandbits_128(&mut self) -> u128 {
        let w0 = u128::from(self.next_u32());
        let w1 = u128::from(self.next_u32()) << 32;
        let w2 = u128::from(self.next_u32()) << 64;
        let w3 = u128::from(self.next_u32()) << 96;
        w0 | w1 | w2 | w3
    }
}

fn format_uuid_v4(raw: u128) -> String {
    let v = (raw & !(0xf000u128 << 64) & !(0xc000_0000_0000_0000u128))
        | (0x4000u128 << 64)
        | 0x8000_0000_0000_0000u128;
    format!(
        "{:08x}-{:04x}-{:04x}-{:04x}-{:012x}",
        (v >> 96) as u32,
        ((v >> 80) & 0xffff) as u16,
        ((v >> 64) & 0xffff) as u16,
        ((v >> 48) & 0xffff) as u16,
        (v & 0xffff_ffff_ffff) as u64,
    )
}

fn round_py(val: f64, decimals: i32) -> f64 {
    let factor = 10_f64.powi(decimals);
    (val * factor).round_ties_even() / factor
}

#[inline]
fn finalize_fnv(mut h: u32) -> u32 {
    h ^= h >> 16;
    h = h.wrapping_mul(2_246_822_507);
    h ^= h >> 13;
    h = h.wrapping_mul(3_266_489_909);
    h ^ (h >> 16)
}

#[inline]
fn hash_prefix_chars(text: &str) -> u32 {
    let mut h = 2_166_136_261u32;
    for ch in text.chars() {
        h ^= ch as u32;
        h = h.wrapping_mul(16_777_619);
    }
    h
}

/// Port of `fnv1a_32` (`sentinel_pow.py:86`).
pub fn fnv1a_32(text: String) -> Result<String, String> {
    let h = finalize_fnv(hash_prefix_chars(&text));
    Ok(format!("{h:08x}"))
}

const NAV_PROBES: [&str; 6] = [
    "doNotTrack\u{2212}null",
    "language\u{2212}en-US",
    "platform\u{2212}Win32",
    "vendor\u{2212}Google Inc.",
    concat!("web", "driver\u{2212}false"),
    "hardwareConcurrency\u{2212}12",
];

const DOC_KEYS: [&str; 13] = [
    "head",
    "body",
    "scripts",
    "URL",
    "documentURI",
    "referrer",
    "title",
    "cookie",
    "readyState",
    "characterSet",
    "contentType",
    "location",
    "hidden",
];

const WIN_KEYS: [&str; 15] = [
    "setTimeout",
    "clearTimeout",
    "fetch",
    "location",
    "history",
    "navigator",
    "document",
    "screen",
    "localStorage",
    "sessionStorage",
    "performance",
    "cancelIdleCallback",
    "requestIdleCallback",
    "matchMedia",
    "indexedDB",
];

fn build_config(device_id: &str, user_agent: &str, impersonate: Option<&str>) -> Vec<Value> {
    let imp_raw = match impersonate {
        Some(s) if !s.is_empty() => s,
        _ => "chrome146",
    };
    let active_imp = imp_raw.trim_matches(is_py_space).to_lowercase();
    let is_firefox = active_imp.starts_with("firefox");

    let seed_str = device_id.trim_matches(is_py_space);
    let ((screen_w, screen_h), (cores, heap_raw), sid) = if !seed_str.is_empty() {
        let hash = Sha256::digest(seed_str.as_bytes());
        let seed_u64 = u64::from_be_bytes([
            hash[0], hash[1], hash[2], hash[3], hash[4], hash[5], hash[6], hash[7],
        ]);
        let mut rng = PyMt19937::from_u64_seed(seed_u64);
        let scr = SCREEN_PROFILES[rng.randbelow(SCREEN_PROFILES.len())];
        let hw = HW_PROFILES[rng.randbelow(HW_PROFILES.len())];
        let _ = rng.randbelow(3);
        let session_id = format_uuid_v4(rng.getrandbits_128());
        (scr, hw, session_id)
    } else {
        let scr = SCREEN_PROFILES[pinned::randbelow(SCREEN_PROFILES.len() as u64) as usize];
        let hw = HW_PROFILES[pinned::randbelow(HW_PROFILES.len() as u64) as usize];
        let _ = pinned::randbelow(3);
        let raw128 = u128::from(pinned::next_u32())
            | (u128::from(pinned::next_u32()) << 32)
            | (u128::from(pinned::next_u32()) << 64)
            | (u128::from(pinned::next_u32()) << 96);
        (scr, hw, format_uuid_v4(raw128))
    };

    let nav_now_ms = pinned::now_secs() * 1000.0;
    let browsing_ms = round_py(25_000.0 + 215_000.0 * pinned::random(), 2);
    let nav_origin = round_py(nav_now_ms - browsing_ms, 1);

    let now_dt = DateTime::from_timestamp(pinned::now_secs().floor() as i64, 0)
        .unwrap_or(DateTime::UNIX_EPOCH);
    let date_str = now_dt
        .format("%a %b %d %Y %H:%M:%S GMT+0000 (Coordinated Universal Time)")
        .to_string();

    let time_origin = if nav_origin != 0.0 {
        nav_origin
    } else {
        pinned::now_secs() * 1000.0 - 45_000.0
    };
    let perf_now = round_py(pinned::now_secs() * 1000.0 - time_origin, 3).max(1000.0);
    let screen_sum = screen_w + screen_h;
    let heap_limit = if is_firefox {
        Value::Null
    } else {
        json!(heap_raw)
    };

    let nav_probe = NAV_PROBES[pinned::randbelow(NAV_PROBES.len() as u64) as usize];
    let doc_key = DOC_KEYS[pinned::randbelow(DOC_KEYS.len() as u64) as usize];
    let win_key = WIN_KEYS[pinned::randbelow(WIN_KEYS.len() as u64) as usize];
    let sdk_url = concat!(
        "https://sentinel.openai.com/sentinel/",
        "20260810913b", // recorded-literal: SDK version identifier
        "/sdk.js"
    );

    vec![
        json!(screen_sum),
        json!(date_str),
        heap_limit,
        json!(1),
        json!(user_agent),
        json!(sdk_url),
        Value::Null,
        json!("en-US"),
        json!("en-US,en"),
        json!(1),
        json!(nav_probe),
        json!(doc_key),
        json!(win_key),
        json!(perf_now),
        json!(sid),
        json!(""),
        json!(cores),
        json!(time_origin),
        json!(0),
        json!(0),
        json!(0),
        json!(0),
        json!(0),
        json!(0),
        json!(i32::from(is_firefox)),
    ]
}

fn b64_json(val: &Value) -> String {
    let raw = serde_json::to_string(val).unwrap_or_default();
    STANDARD.encode(raw.as_bytes())
}

fn fallback_pow_token() -> String {
    let err_tag = concat!("wQ8Lk5FbGpA2NcR9", "dShT6gYjU7VxZ4D");
    format!(
        "gAAAAAB{}{}", // recorded-literal: protocol prefix
        err_tag,
        b64_json(&Value::String("None".to_string()))
    )
}

/// Port of `solve_pow` (`sentinel_pow.py:149`).
pub fn solve_pow(
    seed: String,
    difficulty: String,
    device_id: String,
    user_agent: String,
    impersonate: Option<String>,
) -> Result<String, String> {
    let config = build_config(&device_id, &user_agent, impersonate.as_deref());
    let diff_chars = difficulty.chars().count();
    let cmp_len = diff_chars.min(8);
    let min_hex = "0".repeat(cmp_len);
    if min_hex.as_str() > difficulty.as_str() {
        return Ok(fallback_pow_token());
    }

    let head = serde_json::to_string(&config[..3]).unwrap_or_default();
    let mid = serde_json::to_string(&config[4..9]).unwrap_or_default();
    let tail = serde_json::to_string(&config[10..]).unwrap_or_default();
    let head_slice = &head[..head.len().saturating_sub(1)];
    let mid_slice = &mid[1..mid.len().saturating_sub(1)];
    let tail_slice = &tail[1..];

    let seed_h = hash_prefix_chars(&seed);
    let start_time = pinned::now_secs();
    let mut json_buf = String::with_capacity(head.len() + mid.len() + tail.len() + 32);
    let mut b64_buf = String::with_capacity((json_buf.capacity() * 4) / 3 + 8);

    for nonce in 0..MAX_ATTEMPTS {
        let elapsed_ms = ((pinned::now_secs() - start_time) * 1000.0).round_ties_even() as i64;
        json_buf.clear();
        json_buf.push_str(head_slice);
        json_buf.push(',');
        json_buf.push_str(&nonce.to_string());
        json_buf.push(',');
        json_buf.push_str(mid_slice);
        json_buf.push(',');
        json_buf.push_str(&elapsed_ms.to_string());
        json_buf.push(',');
        json_buf.push_str(tail_slice);

        b64_buf.clear();
        STANDARD.encode_string(json_buf.as_bytes(), &mut b64_buf);

        let mut h = seed_h;
        for &b in b64_buf.as_bytes() {
            h ^= u32::from(b);
            h = h.wrapping_mul(16_777_619);
        }
        let fh = finalize_fnv(h);
        let digest_bytes: [u8; 8] = [
            HEX[((fh >> 28) & 0xf) as usize],
            HEX[((fh >> 24) & 0xf) as usize],
            HEX[((fh >> 20) & 0xf) as usize],
            HEX[((fh >> 16) & 0xf) as usize],
            HEX[((fh >> 12) & 0xf) as usize],
            HEX[((fh >> 8) & 0xf) as usize],
            HEX[((fh >> 4) & 0xf) as usize],
            HEX[(fh & 0xf) as usize],
        ];
        if &digest_bytes[..cmp_len] <= difficulty.as_bytes() {
            return Ok(format!("gAAAAAB{b64_buf}~S")); // recorded-literal: protocol prefix
        }
    }

    Ok(fallback_pow_token())
}

/// Port of `generate_requirements_token` (`sentinel_pow.py:169`).
pub fn generate_requirements_token(
    device_id: String,
    user_agent: String,
    impersonate: Option<String>,
) -> Result<String, String> {
    let mut config = build_config(&device_id, &user_agent, impersonate.as_deref());
    config[3] = json!(1);
    let jitter = (5.0 + 45.0 * pinned::random()).round_ties_even() as i64;
    config[9] = json!(jitter);
    let encoded = b64_json(&Value::Array(config));
    Ok(format!("gAAAAAC{encoded}~S")) // recorded-literal: protocol prefix
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hashes_unicode_codepoints_and_builds_tokens() {
        assert_eq!(fnv1a_32("key_name-1ab".to_string()).unwrap(), "9570753c");
        let req = generate_requirements_token(
            "dev-1".to_string(),
            "Mozilla/5.0".to_string(),
            Some("chrome146".to_string()),
        )
        .unwrap();
        assert!(req.starts_with("gAAAAAC") && req.ends_with("~S"));
        let solved = solve_pow(
            "seed".to_string(),
            "f".to_string(),
            "dev-1".to_string(),
            "Mozilla/5.0".to_string(),
            None,
        )
        .unwrap();
        assert!(solved.ends_with("~S"));
    }
}
