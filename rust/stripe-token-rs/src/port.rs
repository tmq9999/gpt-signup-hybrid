//! The Rust port of `stripe_token.py`.
//!
//! Replace each `unimplemented!` with the port of the source function. Return `Err` where
//! the source throws or raises: the caller gets an error there too. After changing a
//! signature, run `rust-anything refresh` to regenerate the bindings. `rust-anything diff` checks
//! behavior against what the source recorded.

#![forbid(unsafe_code)]

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use serde_json::json;

/// Port of `caesar_shift` (`stripe_token.py:46`).
pub fn caesar_shift(s: String, n: i64) -> Result<String, String> {
    let shift = i128::from(n);
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        let code = ((i128::from(ch as u32) - 32 + shift).rem_euclid(95) + 32) as u8;
        out.push(code as char);
    }
    Ok(out)
}

/// Port of `stripe_encode` (`stripe_token.py:55`).
pub fn stripe_encode(s: String) -> Result<String, String> {
    let char_len = s.chars().count();
    let pad = 3 - (char_len % 3);
    let mut buf = Vec::with_capacity(char_len + pad);
    for ch in s.chars() {
        let ord = ch as u32;
        if ord > 255 {
            return Err("ValueError: code point out of u8 range".to_string());
        }
        buf.push(5u8 ^ (ord as u8));
    }
    buf.resize(char_len + pad, 5u8 ^ b' ');

    let encoded = STANDARD.encode(&buf);
    let mut out = String::with_capacity(encoded.len() + 8);
    for b in encoded.bytes() {
        match b {
            b'A'..=b'Z'
            | b'a'..=b'z'
            | b'0'..=b'9'
            | b'-'
            | b'_'
            | b'.'
            | b'!'
            | b'~'
            | b'*'
            | b'\''
            | b'('
            | b')' => out.push(b as char),
            _ => {
                out.push('%');
                let hi = b >> 4;
                let lo = b & 0x0f;
                out.push(char::from(if hi < 10 { b'0' + hi } else { b'A' + hi - 10 }));
                out.push(char::from(if lo < 10 { b'0' + lo } else { b'A' + lo - 10 }));
            }
        }
    }
    Ok(out)
}

/// Port of `compute_js_checksum` (`stripe_token.py:565`).
pub fn compute_js_checksum(ppage_id: String, shift: i64) -> Result<String, String> {
    let payload = serde_json::to_string(&json!({ "id": ppage_id }))
        .map_err(|e| format!("ValueError: {e}"))?;
    let encoded = stripe_encode(payload)?;
    caesar_shift(encoded, shift)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_encoding_and_shift() {
        assert_eq!(caesar_shift("abc".to_string(), 0).unwrap(), "abc");
        assert_eq!(stripe_encode("ab".to_string()).unwrap(), "ZGcl");
        assert!(stripe_encode("\u{1f600}".to_string()).is_err());
        let chk = compute_js_checksum("abc".to_string(), 11).unwrap();
        assert!(!chk.is_empty());
    }
}
