//! The Rust port of `user_agent_profile.py`.

#![forbid(unsafe_code)]

mod pinned;

use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use unicode_general_category::{GeneralCategory, get_general_category};

const SENTINEL_SDK_VERSION: &str = "20260810913b";
const CURL_IMPERSONATE_PRIMARY: &str = "chrome146";
const CHROME_MAJOR: &str = "146";

const SCREEN_PROFILES: [(i64, i64, f64); 7] = [
    (1920, 1080, 1.0),
    (1920, 1080, 1.25),
    (2560, 1440, 1.0),
    (2560, 1440, 1.25),
    (1536, 864, 1.25),
    (1440, 900, 1.0),
    (1366, 768, 1.0),
];

const HW_PROFILES: [(i64, i64, i64); 5] = [
    (8, 8, 4_294_705_152), // recorded-literal: Chrome x64 V8 jsHeapSizeLimit from user_agent_profile.py
    (12, 8, 4_294_705_152), // recorded-literal: Chrome x64 V8 jsHeapSizeLimit from user_agent_profile.py
    (12, 16, 4_294_967_296),
    (16, 16, 4_294_967_296),
    (8, 8, 2_172_649_472), // recorded-literal: Chrome 8GB V8 jsHeapSizeLimit from user_agent_profile.py
];

const PLATFORM_VERSIONS: [&str; 3] = ["15.0.0", "16.0.0", "19.0.0"];

#[inline]
fn is_py_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

#[inline]
fn is_py_digit(c: char) -> bool {
    c.is_ascii_digit() || matches!(get_general_category(c), GeneralCategory::DecimalNumber)
}

fn norm_impersonate(impersonate: Option<&str>) -> String {
    let raw = match impersonate {
        Some(s) if !s.is_empty() => s,
        _ => CURL_IMPERSONATE_PRIMARY,
    };
    raw.trim_matches(is_py_space).to_lowercase()
}

fn leading_digits(rest: &str) -> Option<&str> {
    let end: usize = rest
        .chars()
        .take_while(|&c| is_py_digit(c))
        .map(char::len_utf8)
        .sum();
    if end == 0 { None } else { Some(&rest[..end]) }
}

fn sec_ch_ua_from_token(token: &str) -> String {
    if token.starts_with("firefox") || token.starts_with("safari") {
        return String::new();
    }
    let major = token
        .strip_prefix("chrome")
        .and_then(leading_digits)
        .unwrap_or(CHROME_MAJOR);
    match major {
        "146" => r#""Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146""#.to_string(),
        "145" => r#""Not:A-Brand";v="99", "Google Chrome";v="145", "Chromium";v="145""#.to_string(),
        "142" => r#""Chromium";v="142", "Google Chrome";v="142", "Not_A Brand";v="99""#.to_string(),
        "136" => r#""Chromium";v="136", "Google Chrome";v="136", "Not.A/Brand";v="99""#.to_string(),
        _ => {
            format!(r#""Chromium";v="{major}", "Not-A.Brand";v="24", "Google Chrome";v="{major}""#)
        }
    }
}

fn user_agent_from_token(token: &str) -> String {
    if let Some(rest) = token.strip_prefix("firefox") {
        let ver = leading_digits(rest).unwrap_or("135");
        return format!(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:{ver}.0) Gecko/20100101 Firefox/{ver}.0"
        );
    }
    let major = token
        .strip_prefix("chrome")
        .and_then(leading_digits)
        .unwrap_or(CHROME_MAJOR);
    format!(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )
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

/// Port of `sec_ch_ua_for_impersonate` (`user_agent_profile.py:60`).
pub fn sec_ch_ua_for_impersonate(impersonate: Option<String>) -> Result<String, String> {
    Ok(sec_ch_ua_from_token(&norm_impersonate(
        impersonate.as_deref(),
    )))
}

/// Port of `user_agent_for_impersonate` (`user_agent_profile.py:73`).
pub fn user_agent_for_impersonate(impersonate: Option<String>) -> Result<String, String> {
    Ok(user_agent_from_token(&norm_impersonate(
        impersonate.as_deref(),
    )))
}

/// Port of `high_entropy_client_hints` (`user_agent_profile.py:116`).
pub fn high_entropy_client_hints() -> Result<Value, String> {
    Ok(json!({
        "sec-ch-ua-platform-version": "\"19.0.0\"",
        "sec-ch-ua-arch": "\"x86\"",
        "sec-ch-ua-bitness": "\"64\"",
    }))
}

/// Port of `common_chrome_headers` (`user_agent_profile.py:130`).
pub fn common_chrome_headers(
    referer: String,
    impersonate: Option<String>,
) -> Result<Value, String> {
    let token = norm_impersonate(impersonate.as_deref());
    let ua = user_agent_from_token(&token);
    let ch_ua = sec_ch_ua_from_token(&token);
    let mut map = Map::new();
    map.insert("User-Agent".to_string(), Value::String(ua));
    map.insert(
        "Accept-Language".to_string(),
        Value::String("en-US,en;q=0.9".to_string()),
    );
    map.insert("Referer".to_string(), Value::String(referer));
    if !ch_ua.is_empty() {
        map.insert("sec-ch-ua".to_string(), Value::String(ch_ua));
        map.insert(
            "sec-ch-ua-mobile".to_string(),
            Value::String("?0".to_string()),
        );
        map.insert(
            "sec-ch-ua-platform".to_string(),
            Value::String("\"Windows\"".to_string()),
        );
    }
    Ok(Value::Object(map))
}

/// Port of `sentinel_navigator_payload` (`user_agent_profile.py:243`).
pub fn sentinel_navigator_payload(
    device_id: Option<String>,
    impersonate: Option<String>,
    page_url: String,
) -> Result<Value, String> {
    let active_imp = norm_impersonate(impersonate.as_deref());
    let is_firefox = active_imp.starts_with("firefox");
    let ua = user_agent_from_token(&active_imp);
    let ch_ua = sec_ch_ua_from_token(&active_imp);

    let mut brands = Vec::new();
    let mut full_list_parts = Vec::new();
    if !ch_ua.is_empty() {
        for chunk in ch_ua.split(',') {
            let chunk = chunk.trim_matches(is_py_space);
            if let Some((b_part, v_part)) = chunk.split_once(';')
                && let Some((_, ver_raw)) = v_part.split_once('=')
            {
                let brand = b_part.trim_matches(is_py_space).trim_matches('"');
                let ver = ver_raw.trim_matches(is_py_space).trim_matches('"');
                let full_ver = if !ver.is_empty() && !ver.contains('.') {
                    format!("{ver}.0.0.0")
                } else {
                    ver.to_string()
                };
                full_list_parts.push(format!("\"{brand}\";v=\"{full_ver}\""));
                brands.push(json!({ "brand": brand, "version": ver }));
            }
        }
    }

    let seed_str = device_id.as_deref().unwrap_or("").trim_matches(is_py_space);
    let ((screen_w, screen_h, dpr), (cores, mem_gb, heap_limit), plat_ver, session_id) =
        if !seed_str.is_empty() {
            let hash = Sha256::digest(seed_str.as_bytes());
            let seed_u64 = u64::from_be_bytes([
                hash[0], hash[1], hash[2], hash[3], hash[4], hash[5], hash[6], hash[7],
            ]);
            let mut rng = PyMt19937::from_u64_seed(seed_u64);
            let scr = SCREEN_PROFILES[rng.randbelow(SCREEN_PROFILES.len())];
            let hw = HW_PROFILES[rng.randbelow(HW_PROFILES.len())];
            let pv = PLATFORM_VERSIONS[rng.randbelow(PLATFORM_VERSIONS.len())];
            let sid = format_uuid_v4(rng.getrandbits_128());
            (scr, hw, pv, sid)
        } else {
            let scr = SCREEN_PROFILES[pinned::randbelow(SCREEN_PROFILES.len() as u64) as usize];
            let hw = HW_PROFILES[pinned::randbelow(HW_PROFILES.len() as u64) as usize];
            let pv = PLATFORM_VERSIONS[pinned::randbelow(PLATFORM_VERSIONS.len() as u64) as usize];
            let raw128 = u128::from(pinned::next_u32())
                | (u128::from(pinned::next_u32()) << 32)
                | (u128::from(pinned::next_u32()) << 64)
                | (u128::from(pinned::next_u32()) << 96);
            (scr, hw, pv, format_uuid_v4(raw128))
        };

    let now_ms = pinned::now_secs() * 1000.0;
    let browsing_ms = round_py(25_000.0 + 215_000.0 * pinned::random(), 2);
    let time_origin = round_py(now_ms - browsing_ms, 1);

    let major = ["Chrome/", "Firefox/"]
        .iter()
        .filter_map(|p| ua.find(p).map(|idx| (idx, &ua[idx + p.len()..])))
        .min_by_key(|(idx, _)| *idx)
        .and_then(|(_, rest)| leading_digits(rest))
        .unwrap_or(CHROME_MAJOR);

    Ok(json!({
        "user_agent": ua,
        "impersonate": active_imp,
        "browser_family": if is_firefox { "firefox" } else { "chrome" },
        "language": "en-US",
        "lang": "en-US",
        "lang_full": "en-US,en;q=0.9",
        "languages": ["en-US", "en"],
        "navigator_platform": "Win32",
        "navigator_vendor": if is_firefox { "" } else { "Google Inc." },
        "max_touch_points": 0,
        "hardware_concurrency": cores,
        "device_memory": mem_gb,
        "js_heap_size_limit": heap_limit,
        "device_pixel_ratio": dpr,
        "screen": format!("{screen_w}x{screen_h}"),
        "screen_width": screen_w,
        "screen_height": screen_h,
        "time_origin": time_origin,
        "performance_now": browsing_ms,
        "timezone": "UTC",
        "timezone_name": "Coordinated Universal Time",
        "timezone_offset_minutes": 0,
        "session_id": session_id,
        "page_url": page_url,
        "script_src": format!("https://sentinel.openai.com/sentinel/{SENTINEL_SDK_VERSION}/sdk.js"),
        "chrome_major": major,
        "chrome_full_version": format!("{major}.0.0.0"),
        "sec_ch_ua": ch_ua,
        "sec_ch_ua_brands": brands,
        "sec_ch_ua_full_version_list": full_list_parts.join(", "),
        "sec_ch_ua_mobile": false,
        "sec_ch_ua_platform": "Windows",
        "sec_ch_ua_platform_version": plat_ver,
        "sec_ch_ua_arch": "x86",
        "sec_ch_ua_bitness": "64",
        "sec_ch_ua_model": "",
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_chrome_and_firefox_headers() {
        let ua = user_agent_for_impersonate(Some("chrome145".to_string())).unwrap();
        assert!(ua.contains("Chrome/145.0.0.0"));
        let ch = sec_ch_ua_for_impersonate(Some("chrome145".to_string())).unwrap();
        assert!(ch.contains("\"Google Chrome\";v=\"145\""));
        assert_eq!(
            sec_ch_ua_for_impersonate(Some("firefox135".to_string())).unwrap(),
            ""
        );
    }

    #[test]
    fn seeded_navigator_payload_matches_cpython_mt19937() {
        let p = sentinel_navigator_payload(
            Some("hello".to_string()),
            None,
            "https://auth.openai.com/".to_string(),
        )
        .unwrap();
        assert_eq!(p["session_id"], "9b35c616-152e-40c7-99ca-c191373e6663");
        assert_eq!(p["screen"], "1536x864");
    }
}
