//! The Rust port of `mail_providers.py`.

#![forbid(unsafe_code)]

use unicode_general_category::{GeneralCategory, get_general_category};

#[inline]
fn is_py_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

#[inline]
fn is_py_digit(c: char) -> bool {
    c.is_ascii_digit() || matches!(get_general_category(c), GeneralCategory::DecimalNumber)
}

#[inline]
fn eq_ci(c: char, ascii_lower: u8) -> bool {
    if c.is_ascii() {
        c.to_ascii_lowercase() == (ascii_lower as char)
    } else {
        c == '\u{017f}' && ascii_lower == b's'
    }
}

fn match_word(chars: &[char], pos: usize, word: &[u8]) -> Option<usize> {
    if pos + word.len() > chars.len() {
        return None;
    }
    for (idx, &b) in word.iter().enumerate() {
        if !eq_ci(chars[pos + idx], b) {
            return None;
        }
    }
    Some(pos + word.len())
}

fn consume_spaces_plus(chars: &[char], pos: usize) -> Option<usize> {
    let mut p = pos;
    while p < chars.len() && is_py_space(chars[p]) {
        p += 1;
    }
    if p > pos { Some(p) } else { None }
}

fn match_otp_keyword(chars: &[char], start: usize) -> Option<usize> {
    if let Some(p1) = match_word(chars, start, b"verification")
        && let Some(p2) = consume_spaces_plus(chars, p1)
        && let Some(p3) = match_word(chars, p2, b"code")
    {
        return Some(p3);
    }
    if let Some(mut p1) = match_word(chars, start, b"one") {
        while p1 < chars.len() && (chars[p1] == '-' || is_py_space(chars[p1])) {
            p1 += 1;
        }
        if let Some(p2) = match_word(chars, p1, b"time")
            && let Some(p3) = consume_spaces_plus(chars, p2)
        {
            if let Some(p4) = match_word(chars, p3, b"password") {
                return Some(p4);
            }
            if let Some(p4) = match_word(chars, p3, b"code") {
                return Some(p4);
            }
        }
    }
    if let Some(p1) = match_word(chars, start, b"security")
        && let Some(p2) = consume_spaces_plus(chars, p1)
        && let Some(p3) = match_word(chars, p2, b"code")
    {
        return Some(p3);
    }
    if let Some(p1) = match_word(chars, start, b"login")
        && let Some(p2) = consume_spaces_plus(chars, p1)
        && let Some(p3) = match_word(chars, p2, b"code")
    {
        return Some(p3);
    }
    None
}

fn strip_html_and_urls(subject: &str, body: &str) -> Vec<char> {
    let mut combined = String::with_capacity(subject.len() + body.len() + 1);
    combined.push_str(subject);
    combined.push('\n');
    combined.push_str(body);

    let bytes = combined.as_bytes();
    let mut no_tags = String::with_capacity(combined.len());
    let mut idx = 0usize;
    while idx < bytes.len() {
        if bytes[idx] == b'<' {
            if let Some(rel_end) = bytes[idx + 1..].iter().position(|&b| b == b'>') {
                no_tags.push(' ');
                idx += rel_end + 2;
                continue;
            }
            no_tags.push_str(&combined[idx..]);
            break;
        }
        let ch = combined[idx..].chars().next().unwrap_or('\0');
        no_tags.push(ch);
        idx += ch.len_utf8();
    }

    let mut out = Vec::with_capacity(no_tags.len());
    let mut rest = no_tags.as_str();
    while !rest.is_empty() {
        let url_after = rest
            .strip_prefix("https://")
            .or_else(|| rest.strip_prefix("http://"));
        if let Some(after_scheme) = url_after
            && let Some(first) = after_scheme.chars().next()
            && !is_py_space(first)
        {
            out.push(' ');
            let consumed: usize = after_scheme
                .chars()
                .take_while(|&c| !is_py_space(c))
                .map(char::len_utf8)
                .sum();
            rest = &after_scheme[consumed..];
            continue;
        }
        let ch = rest.chars().next().unwrap_or('\0');
        out.push(ch);
        rest = &rest[ch.len_utf8()..];
    }
    out
}

/// Port of `extract_otp` (`mail_providers.py:77`).
pub fn extract_otp(subject: String, body: String) -> Result<Option<String>, String> {
    let chars = strip_html_and_urls(&subject, &body);
    let n = chars.len();
    for i in 0..n {
        if let Some(kw_end) = match_otp_keyword(&chars, i) {
            let max_gap = (0..40usize)
                .take_while(|&k| kw_end + k < n && !chars[kw_end + k].is_ascii_digit())
                .count();
            for gap in (0..=max_gap).rev() {
                let d_start = kw_end + gap;
                if d_start + 6 <= n && chars[d_start..d_start + 6].iter().all(|&c| is_py_digit(c)) {
                    return Ok(Some(chars[d_start..d_start + 6].iter().collect()));
                }
            }
        }
        if i + 6 <= n
            && (i == 0 || !is_py_digit(chars[i - 1]))
            && chars[i..i + 6].iter().all(|&c| is_py_digit(c))
            && (i + 6 == n || !is_py_digit(chars[i + 6]))
        {
            return Ok(Some(chars[i..i + 6].iter().collect()));
        }
    }
    Ok(None)
}

fn contains_ascii_ci(haystack: &[u8], needle: &[u8]) -> bool {
    haystack
        .windows(needle.len())
        .any(|w| w.eq_ignore_ascii_case(needle))
}

/// Port of `is_openai_sender` (`mail_providers.py:110`).
pub fn is_openai_sender(sender: String) -> Result<bool, String> {
    if sender.is_ascii() {
        let b = sender.as_bytes();
        return Ok(contains_ascii_ci(b, b"openai.com") || contains_ascii_ci(b, b"noreply@openai"));
    }
    let lowered = sender.to_lowercase();
    Ok(lowered.contains("openai.com") || lowered.contains("noreply@openai"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extracts_codes_after_stripping_html_and_links() {
        let code = extract_otp(
            "Your ChatGPT code".to_string(),
            "<html><a href=\"https://openai.com/111111\">link</a><div>Verification code: 482910</div></html>".to_string(),
        )
        .unwrap();
        assert_eq!(code.as_deref(), Some("482910"));
        assert!(is_openai_sender("noreply@tm.openai.com".to_string()).unwrap());
        assert!(!is_openai_sender("user@example.com".to_string()).unwrap());
    }
}
