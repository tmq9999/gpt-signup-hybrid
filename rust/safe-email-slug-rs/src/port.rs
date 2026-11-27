//! The Rust port of `session_store.py`.

#![forbid(unsafe_code)]

use unicode_general_category::{GeneralCategory, get_general_category};

#[inline]
fn is_allowed_ascii(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-' | b'@')
}

#[inline]
fn is_python_isalnum_non_ascii(c: char) -> bool {
    if !c.is_alphanumeric() {
        return false;
    }
    matches!(
        get_general_category(c),
        GeneralCategory::UppercaseLetter
            | GeneralCategory::LowercaseLetter
            | GeneralCategory::TitlecaseLetter
            | GeneralCategory::ModifierLetter
            | GeneralCategory::OtherLetter
            | GeneralCategory::DecimalNumber
            | GeneralCategory::LetterNumber
            | GeneralCategory::OtherNumber
    )
}

/// Port of `safe_email_slug` (`session_store.py:32`).
pub fn safe_email_slug(email: String) -> Result<String, String> {
    if email.is_empty() {
        return Ok("unknown".to_string());
    }
    if email.is_ascii() {
        let mut bytes = email.into_bytes();
        for b in &mut bytes {
            if !is_allowed_ascii(*b) {
                *b = b'_';
            }
        }
        return String::from_utf8(bytes).map_err(|e| format!("UnicodeError: {e}"));
    }

    let mut out = String::with_capacity(email.len());
    for c in email.chars() {
        if c.is_ascii() {
            out.push(if is_allowed_ascii(c as u8) { c } else { '_' });
        } else if is_python_isalnum_non_ascii(c) {
            out.push(c);
        } else {
            out.push('_');
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_returns_unknown() {
        assert_eq!(safe_email_slug(String::new()).unwrap(), "unknown");
    }

    #[test]
    fn preserves_ascii_email_chars_and_replaces_plus_and_slash() {
        assert_eq!(
            safe_email_slug("nancy.campbell+050@gmail.com".to_string()).unwrap(),
            "nancy.campbell_050@gmail.com"
        );
        assert_eq!(
            safe_email_slug("helen.carter/t090@hotmail.com".to_string()).unwrap(),
            "helen.carter_t090@hotmail.com"
        );
    }

    #[test]
    fn matches_python_isalnum_on_unicode_marks_and_numbers() {
        assert_eq!(safe_email_slug("कि ٣٤".to_string()).unwrap(), "क__٣٤");
        assert_eq!(
            safe_email_slug("a²b x½ y①".to_string()).unwrap(),
            "a²b_x½_y①"
        );
        assert_eq!(safe_email_slug("aⅠb Ⅻ".to_string()).unwrap(), "aⅠb_Ⅻ");
    }
}
