//! The Rust port of `payment_link.py`.

#![forbid(unsafe_code)]

use serde_json::Value;

struct SplitUrl {
    scheme: String,
    has_netloc: bool,
    netloc: String,
    path_and_rest: String,
}

fn py_urlsplit(raw: &str) -> Result<SplitUrl, String> {
    let cleaned: String = raw
        .chars()
        .filter(|&c| !matches!(c, '\t' | '\r' | '\n'))
        .collect();
    let mut scheme = String::new();
    let mut rest = cleaned.as_str();

    if let Some(colon_idx) = rest.find(':')
        && colon_idx > 0
    {
        let cand = &rest[..colon_idx];
        let mut chars = cand.chars();
        let valid_first = chars.next().is_some_and(|c| c.is_ascii_alphabetic());
        let valid_rest = chars.all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.'));
        if valid_first && valid_rest {
            scheme = cand.to_ascii_lowercase();
            rest = &rest[colon_idx + 1..];
        }
    }

    if let Some(after_slashes) = rest.strip_prefix("//") {
        let delim = after_slashes
            .find(['/', '?', '#'])
            .unwrap_or(after_slashes.len());
        let netloc = &after_slashes[..delim];
        let host_part = netloc.rsplit_once('@').map_or(netloc, |(_, h)| h);
        let open_br = host_part.contains('[');
        let close_br = host_part.contains(']');
        if open_br != close_br {
            return Err("ValueError: Invalid IPv6 URL".to_string());
        }
        Ok(SplitUrl {
            scheme,
            has_netloc: true,
            netloc: netloc.to_string(),
            path_and_rest: after_slashes[delim..].to_string(),
        })
    } else {
        Ok(SplitUrl {
            scheme,
            has_netloc: false,
            netloc: String::new(),
            path_and_rest: rest.to_string(),
        })
    }
}

fn extract_hostname(split: &SplitUrl) -> Option<String> {
    if !split.has_netloc {
        return None;
    }
    let userinfo_stripped = split
        .netloc
        .rsplit_once('@')
        .map_or(split.netloc.as_str(), |(_, h)| h);
    if let Some(after_open) = userinfo_stripped.strip_prefix('[') {
        let inside = after_open.split_once(']')?.0;
        return Some(inside.to_lowercase());
    }
    let host = userinfo_stripped
        .split_once(':')
        .map_or(userinfo_stripped, |(h, _)| h);
    if host.is_empty() {
        None
    } else {
        Some(host.to_lowercase())
    }
}

/// Port of `replace_stripe_host` (`payment_link.py:118`).
pub fn replace_stripe_host(url: String) -> Result<String, String> {
    let split = py_urlsplit(&url)?;
    if extract_hostname(&split).as_deref() == Some("checkout.stripe.com") {
        let mut out = String::with_capacity(url.len());
        if !split.scheme.is_empty() {
            out.push_str(&split.scheme);
            out.push(':');
        }
        out.push_str("//pay.openai.com");
        out.push_str(&split.path_and_rest);
        return Ok(out);
    }
    Ok(url)
}

/// Port of `extract_cs_session_id` (`payment_link.py:499`).
pub fn extract_cs_session_id(payment_url: String) -> Result<Option<String>, String> {
    let bytes = payment_url.as_bytes();
    let mut i = 0usize;
    while i + 9 <= bytes.len() {
        if bytes[i..].starts_with(b"cs_live_") || bytes[i..].starts_with(b"cs_test_") {
            let start = i;
            let mut end = i + 8;
            while end < bytes.len() && bytes[end].is_ascii_alphanumeric() {
                end += 1;
            }
            if end > i + 8 {
                return Ok(Some(payment_url[start..end].to_string()));
            }
        }
        i += 1;
    }
    Ok(None)
}

/// Port of `is_midtrans_url` (`payment_link.py:514`).
pub fn is_midtrans_url(value: String) -> Result<bool, String> {
    let Ok(split) = py_urlsplit(&value) else {
        return Ok(false);
    };
    if split.scheme != "https" {
        return Ok(false);
    }
    let Some(host) = extract_hostname(&split) else {
        return Ok(false);
    };
    Ok(host == "midtrans.com" || host.ends_with(".midtrans.com"))
}

fn slice_chars(s: &str, max_chars: usize) -> String {
    match s.char_indices().nth(max_chars) {
        Some((byte_idx, _)) => s[..byte_idx].to_string(),
        None => s.to_string(),
    }
}

fn is_json_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn py_repr_str(s: &str) -> String {
    let use_double = s.contains('\'') && !s.contains('"');
    let quote = if use_double { '"' } else { '\'' };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(quote);
    for ch in s.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if (c as u32) < 0x20 || (c as u32) == 0x7f => {
                out.push_str(&format!("\\x{:02x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

fn py_repr_value(v: &Value) -> String {
    match v {
        Value::Null => "None".to_string(),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        Value::Number(n) => n.to_string(),
        Value::String(s) => py_repr_str(s),
        Value::Array(arr) => {
            let items: Vec<String> = arr.iter().map(py_repr_value).collect();
            format!("[{}]", items.join(", "))
        }
        Value::Object(map) => {
            let items: Vec<String> = map
                .iter()
                .map(|(k, val)| format!("{}: {}", py_repr_str(k), py_repr_value(val)))
                .collect();
            format!("{{{}}}", items.join(", "))
        }
    }
}

fn py_str_value(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => py_repr_value(other),
    }
}

/// Port of `summarize_stripe_error` (`payment_link.py:643`).
pub fn summarize_stripe_error(body: String) -> Result<String, String> {
    let Ok(Value::Object(data)) = serde_json::from_str::<Value>(&body) else {
        return Ok(slice_chars(&body, 600));
    };
    let Some(Value::Object(err)) = data.get("error") else {
        return Ok(slice_chars(&body, 600));
    };

    let mut parts: Vec<String> = Vec::new();
    for key in ["type", "code", "decline_code", "advice_code", "doc_url"] {
        if let Some(val) = err.get(key)
            && is_json_truthy(val)
        {
            parts.push(format!("{key}={}", py_str_value(val)));
        }
    }

    if let Some(msg) = err.get("message")
        && is_json_truthy(msg)
    {
        parts.push(format!("message={}", py_repr_value(msg)));
    }

    for nested_key in ["last_setup_error", "last_payment_error"] {
        if let Some(Value::Object(nested)) = err.get(nested_key) {
            let mut sub_entries: Vec<String> = Vec::new();
            for k in ["code", "decline_code", "message", "type"] {
                if let Some(v) = nested.get(k)
                    && is_json_truthy(v)
                {
                    sub_entries.push(format!("{}: {}", py_repr_str(k), py_repr_value(v)));
                }
            }
            if !sub_entries.is_empty() {
                parts.push(format!("{nested_key}={{{}}}", sub_entries.join(", ")));
            }
        }
    }

    if parts.is_empty() {
        Ok(slice_chars(&body, 600))
    } else {
        Ok(parts.join(" "))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rewrites_stripe_host_and_validates_midtrans() {
        assert_eq!(
            replace_stripe_host("https://checkout.stripe.com/c/pay/cs_live_abc123?x=1".to_string())
                .unwrap(),
            "https://pay.openai.com/c/pay/cs_live_abc123?x=1"
        );
        assert_eq!(
            extract_cs_session_id("https://pay.openai.com/c/pay/cs_live_AbC9#fid".to_string())
                .unwrap()
                .as_deref(),
            Some("cs_live_AbC9")
        );
        assert!(
            is_midtrans_url("https://app.midtrans.com/snap/v4/redirection/tok".to_string())
                .unwrap()
        );
        assert!(!is_midtrans_url("http://app.midtrans.com/snap".to_string()).unwrap());
    }

    #[test]
    fn summarizes_stripe_json_errors() {
        let raw = r#"{"error":{"type":"card_error","code":"card_declined","decline_code":"generic_decline","message":"Your card was declined."}}"#;
        let summary = summarize_stripe_error(raw.to_string()).unwrap();
        assert_eq!(
            summary,
            "type=card_error code=card_declined decline_code=generic_decline message='Your card was declined.'"
        );
    }
}
