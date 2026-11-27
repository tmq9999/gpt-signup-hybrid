//! The Rust port of `totp_helper.py`.

#![forbid(unsafe_code)]

mod pinned;

use hmac::{Hmac, Mac};
use sha1::Sha1;
use unicode_normalization::UnicodeNormalization;

fn is_py_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

fn decode_b32(sec: &str) -> Result<Vec<u8>, String> {
    let padded_len = sec.len().div_ceil(8) * 8;
    let data_len = sec.bytes().take_while(|&b| b != b'=').count();
    let out_last = match padded_len - data_len {
        0 => 5,
        1 => 4,
        3 => 3,
        4 => 2,
        6 => 1,
        _ => return Err("binascii.Error: bad base32 padding".to_string()),
    };
    let n_blocks = padded_len / 8;
    let sb = sec.as_bytes();
    let mut out = Vec::with_capacity(n_blocks * 5);
    for blk in 0..n_blocks {
        let acc = (0..8).fold(0u64, |a, j| {
            let v = match sb.get(blk * 8 + j).copied().unwrap_or(b'=') {
                b @ b'A'..=b'Z' => u64::from(b - b'A'),
                b @ b'2'..=b'7' => u64::from(b - b'2' + 26),
                _ => 0,
            };
            (a << 5) | v
        });
        let take = if blk + 1 == n_blocks { out_last } else { 5 };
        out.extend_from_slice(&acc.to_be_bytes()[3..3 + take]);
    }
    Ok(out)
}

fn hotp_from_key(key: &[u8], counter: u64) -> Result<String, String> {
    let mut mac = Hmac::<Sha1>::new_from_slice(key).map_err(|e| format!("ValueError: {e}"))?;
    mac.update(&counter.to_be_bytes());
    let d = mac.finalize().into_bytes();
    let off = (d[19] & 0x0f) as usize;
    let code = u32::from_be_bytes([d[off] & 0x7f, d[off + 1], d[off + 2], d[off + 3]]);
    Ok(format!("{:06}", code % 1_000_000))
}

fn check_finite(f: f64) -> Result<f64, String> {
    if f.is_nan() {
        Err("ValueError: float is NaN".to_string())
    } else if f.is_infinite() {
        Err("OverflowError: float is infinite".to_string())
    } else {
        Ok(f)
    }
}

fn pct_encode(s: &str, allow_slash: bool) -> String {
    let mut out = String::with_capacity(s.len());
    for &b in s.as_bytes() {
        if b.is_ascii_alphanumeric()
            || matches!(b, b'_' | b'.' | b'-' | b'~')
            || (allow_slash && b == b'/')
        {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

pub fn normalize_secret(raw: String) -> Result<String, String> {
    let mut s = String::with_capacity(raw.len());
    for ch in raw.trim_matches(is_py_space).chars() {
        if ch != ' ' && ch != '-' {
            s.extend(ch.to_uppercase());
        }
    }
    if s.is_empty() {
        return Err("totp_helper.TotpError: secret rỗng".to_string());
    }
    let bytes = s.as_bytes();
    let end = bytes.iter().position(|&b| b == b'=').unwrap_or(bytes.len());
    if end == 0
        || !bytes[..end]
            .iter()
            .all(|&b| matches!(b, b'A'..=b'Z' | b'2'..=b'7'))
        || !bytes[end..].iter().all(|&b| b == b'=')
    {
        return Err(format!("totp_helper.TotpError: invalid base32: '{s}'"));
    }
    Ok(s)
}

pub fn generate_code(secret: String, at: Option<f64>) -> Result<String, String> {
    let sec = normalize_secret(secret)?;
    let counter = match at {
        Some(f) => {
            let t = check_finite(f)?.trunc();
            if !(0.0..=32_535_244_799.0).contains(&t) {
                return Err("OSError: timestamp out of range".to_string());
            }
            (t as i64) / 30
        }
        None => (pinned::now_secs() as i64) / 30,
    };
    if counter < 0 {
        return Err("ValueError: negative counter".to_string());
    }
    hotp_from_key(&decode_b32(&sec)?, counter as u64)
}

pub fn time_remaining(at: Option<f64>) -> Result<i64, String> {
    let f = check_finite(at.unwrap_or_else(pinned::now_secs))?;
    let max_exact = (1u64 << 53) as f64;
    let rem = if f.abs() < max_exact {
        (f.trunc() as i64).rem_euclid(30)
    } else {
        let bits = f.to_bits();
        let mant = ((bits & 0x000f_ffff_ffff_ffff) | (1u64 << 52)) % 30;
        let shift = ((bits >> 52) & 0x7ff) as u32 - 1075;
        let mag = ((mant * [2u64, 4, 8, 16][((shift - 1) % 4) as usize]) % 30) as i64;
        if f.is_sign_negative() {
            (-mag).rem_euclid(30)
        } else {
            mag
        }
    };
    Ok(30 - rem)
}

pub fn provisioning_uri(secret: String, account: String, issuer: String) -> Result<String, String> {
    let sec = pct_encode(&normalize_secret(secret)?, false);
    let name = pct_encode(
        if account.is_empty() {
            "Secret"
        } else {
            &account
        },
        true,
    );
    if issuer.is_empty() {
        Ok(format!("otpauth://totp/{name}?secret={sec}"))
    } else {
        let iss_lbl = pct_encode(&issuer, true);
        let iss_q = pct_encode(&issuer, false);
        Ok(format!(
            "otpauth://totp/{iss_lbl}:{name}?secret={sec}&issuer={iss_q}"
        ))
    }
}

pub fn verify_code(secret: String, code: String, valid_window: i64) -> Result<bool, String> {
    let sec = normalize_secret(secret)?;
    if valid_window < 0 {
        return Ok(false);
    }
    let counter = (pinned::now_secs() as i64) / 30;
    let Some(start) = counter.checked_sub(valid_window).filter(|&s| s >= 0) else {
        return Err("ValueError: negative counter".to_string());
    };
    let end = counter.saturating_add(valid_window);
    let norm_code: String = code.nfkc().collect();
    let key = decode_b32(&sec)?;
    for c in start..=end {
        if norm_code == hotp_from_key(&key, c as u64)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_and_generates_totp() {
        let sec = normalize_secret("b2p3 oqcc-xinl hgpu".to_string()).unwrap();
        assert_eq!(sec, "B2P3OQCCXINLHGPU");
        assert_eq!(generate_code(sec, Some(1_700_000_000.0)).unwrap().len(), 6);
        assert!(normalize_secret(String::new()).is_err());
    }

    #[test]
    fn builds_uri_and_computes_time_remaining() {
        let uri = provisioning_uri(
            "JBSWY3DP".to_string(),
            "u@x.io".to_string(),
            "GPT".to_string(),
        )
        .unwrap();
        assert_eq!(
            uri,
            "otpauth://totp/GPT:u%40x.io?secret=JBSWY3DP&issuer=GPT"
        );
        assert_eq!(time_remaining(Some(-2.5)).unwrap(), 2);
        assert_eq!(time_remaining(Some(f64::MAX)).unwrap(), 22);
    }
}
