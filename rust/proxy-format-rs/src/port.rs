//! The Rust port of `web/proxy_format.py`.

#![forbid(unsafe_code)]

mod pinned;

const SID_ALPHABET: &[u8; 36] = b"abcdefghijklmnopqrstuvwxyz0123456789";

#[inline]
fn is_py_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

#[inline]
fn is_s_fold(c: char) -> bool {
    matches!(c, 's' | 'S' | '\u{017f}')
}

#[inline]
fn is_i_fold(c: char) -> bool {
    matches!(c, 'i' | 'I' | '\u{0131}')
}

#[inline]
fn is_d_fold(c: char) -> bool {
    matches!(c, 'd' | 'D')
}

fn match_sid_at(s: &str) -> Option<usize> {
    let mut chars = s.chars();
    if chars.next()? != '{' {
        return None;
    }
    let c1 = chars.next()?;
    if !is_s_fold(c1) {
        return None;
    }
    let c2 = chars.next()?;
    if !is_i_fold(c2) {
        return None;
    }
    let c3 = chars.next()?;
    if !is_d_fold(c3) {
        return None;
    }
    if chars.next()? != '}' {
        return None;
    }
    Some(1 + c1.len_utf8() + c2.len_utf8() + c3.len_utf8() + 1)
}

fn has_sid_template(s: &str) -> bool {
    for (idx, ch) in s.char_indices() {
        if ch == '{' && match_sid_at(&s[idx..]).is_some() {
            return true;
        }
    }
    false
}

fn replace_sid_template(s: &str, sid: &str) -> String {
    let mut out = String::with_capacity(s.len() + sid.len());
    let mut idx = 0;
    while idx < s.len() {
        if s.as_bytes()[idx] == b'{'
            && let Some(consumed) = match_sid_at(&s[idx..])
        {
            out.push_str(sid);
            idx += consumed;
            continue;
        }
        if let Some(ch) = s[idx..].chars().next() {
            out.push(ch);
            idx += ch.len_utf8();
        } else {
            break;
        }
    }
    out
}

fn pct_encode_all(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for &b in s.as_bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-' | b'~') {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

/// Port of `sanitize_proxy_text` (`web/proxy_format.py:35`).
pub fn sanitize_proxy_text(text: String) -> Result<String, String> {
    if !text.contains("//") || !text.contains('@') {
        return Ok(text);
    }
    let mut out = String::with_capacity(text.len());
    let mut idx = 0;
    while idx < text.len() {
        if text[idx..].starts_with("//") {
            let after = &text[idx + 2..];
            let mut consumed = 0usize;
            let mut hit_at = false;
            for ch in after.chars() {
                if ch == '@' {
                    hit_at = consumed > 0;
                    break;
                }
                if ch == '/' || is_py_space(ch) {
                    break;
                }
                consumed += ch.len_utf8();
            }
            if hit_at {
                out.push_str("//***@");
                idx += 2 + consumed + 1;
                continue;
            }
            out.push('/');
            idx += 1;
            continue;
        }
        if let Some(ch) = text[idx..].chars().next() {
            out.push(ch);
            idx += ch.len_utf8();
        } else {
            break;
        }
    }
    Ok(out)
}

/// Port of `gen_sid` (`web/proxy_format.py:42`).
pub fn gen_sid(length: i64) -> Result<String, String> {
    if length <= 0 {
        return Ok(String::new());
    }
    let cap = usize::try_from(length).map_err(|_| "OverflowError: length too large".to_string())?;
    let mut out = String::with_capacity(cap);
    for _ in 0..cap {
        let idx = pinned::randbelow(SID_ALPHABET.len() as u64) as usize;
        out.push(SID_ALPHABET[idx] as char);
    }
    Ok(out)
}

/// Port of `has_template` (`web/proxy_format.py:47`).
pub fn has_template(line: String) -> Result<bool, String> {
    Ok(!line.is_empty() && has_sid_template(&line))
}

/// Port of `materialize_proxy` (`web/proxy_format.py:52`).
pub fn materialize_proxy(line: String, sid_len: i64) -> Result<String, String> {
    let trimmed = line.trim_matches(is_py_space);
    if trimmed.is_empty() {
        return Err("ValueError: empty proxy line".to_string());
    }
    let work = if has_sid_template(trimmed) {
        let sid = gen_sid(sid_len)?;
        replace_sid_template(trimmed, &sid)
    } else {
        trimmed.to_string()
    };

    if work.contains("://") {
        return Ok(work);
    }

    if let Some(at_pos) = work.rfind('@') {
        let after_at = &work[at_pos + 1..];
        if let Some(colon_pos) = after_at.rfind(':')
            && colon_pos > 0
        {
            let host = &after_at[..colon_pos];
            let port = &after_at[colon_pos + 1..];
            if !host.is_empty() && !port.is_empty() && port.chars().all(|c| c.is_numeric()) {
                return Ok(format!("http://{work}"));
            }
        }
    }

    let parts: Vec<&str> = work.splitn(4, ':').collect();
    match parts.as_slice() {
        [host, port] => Ok(format!("http://{host}:{port}")),
        [host, port, user] => Ok(format!("http://{}@{host}:{port}", pct_encode_all(user))),
        [host, port, user, pwd] => Ok(format!(
            "http://{}:{}@{host}:{port}",
            pct_encode_all(user),
            pct_encode_all(pwd)
        )),
        _ => Err(format!(
            "ValueError: invalid proxy format (need host:port[:user[:pass]]): '{work}'"
        )),
    }
}

/// Port of `mask_proxy` (`web/proxy_format.py:109`).
pub fn mask_proxy(url: Option<String>) -> Result<String, String> {
    let Some(u) = url.filter(|s| !s.is_empty()) else {
        return Ok("direct".to_string());
    };
    if let Some((scheme, rest)) = u.split_once("://") {
        if let Some((_, host_part)) = rest.rsplit_once('@') {
            return Ok(format!("{scheme}://***@{host_part}"));
        }
        return Ok(u);
    }
    if let Some((_, host_part)) = u.rsplit_once('@') {
        return Ok(format!("***@{host_part}"));
    }
    let parts: Vec<&str> = u.splitn(4, ':').collect();
    if parts.len() >= 3 {
        return Ok(format!("***@{}:{}", parts[0], parts[1]));
    }
    Ok(u)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn materializes_colon_and_credential_at_formats() {
        assert_eq!(
            materialize_proxy("1.2.3.4:8080:u:p:1".to_string(), 8).unwrap(),
            "http://u:p%3A1@1.2.3.4:8080"
        );
        assert_eq!(
            materialize_proxy("user:pass@1.2.3.4:8080".to_string(), 8).unwrap(),
            "http://user:pass@1.2.3.4:8080"
        );
        assert!(materialize_proxy(String::new(), 8).is_err());
    }

    #[test]
    fn masks_and_sanitizes_credentials() {
        assert_eq!(mask_proxy(None).unwrap(), "direct");
        assert_eq!(
            mask_proxy(Some("http://u:p@1.2.3.4:8080".to_string())).unwrap(),
            "http://***@1.2.3.4:8080"
        );
        assert_eq!(
            sanitize_proxy_text("err at http://u:p@1.2.3.4:8080 ok".to_string()).unwrap(),
            "err at http://***@1.2.3.4:8080 ok"
        );
    }
}
