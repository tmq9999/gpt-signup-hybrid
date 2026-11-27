//! The Rust port of `codex_auth/oauth.py`.

#![forbid(unsafe_code)]

mod pinned;

use base64::Engine as _;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use chrono::DateTime;
use serde_json::{Map, Value, json};

fn decode_jwt_payload(jwt: &str) -> Option<Map<String, Value>> {
    let mut parts = jwt.split('.');
    let p0 = parts.next()?;
    let p1 = parts.next()?;
    let p2 = parts.next()?;
    if parts.next().is_some() || p0.is_empty() || p1.is_empty() || p2.is_empty() {
        return None;
    }

    let mut filtered = Vec::with_capacity(p1.len());
    for b in p1.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' => filtered.push(b),
            b'+' => filtered.push(b'-'),
            b'/' => filtered.push(b'_'),
            b'=' => break,
            _ => {}
        }
    }
    if filtered.len() % 4 == 1 {
        return None;
    }
    let raw = URL_SAFE_NO_PAD.decode(&filtered).ok()?;
    match serde_json::from_slice::<Value>(&raw).ok()? {
        Value::Object(map) => Some(map),
        _ => None,
    }
}

fn account_id_from_str(id_token: &str) -> Option<String> {
    let claims = decode_jwt_payload(id_token)?;
    let Value::Object(auth) = claims.get("https://api.openai.com/auth")? else {
        return None;
    };
    match auth.get("chatgpt_account_id") {
        Some(Value::String(acc)) if !acc.is_empty() => Some(acc.clone()),
        _ => None,
    }
}

/// Port of `extract_account_id` (`codex_auth/oauth.py:167`).
pub fn extract_account_id(id_token: String) -> Result<Option<String>, String> {
    Ok(account_id_from_str(&id_token))
}

fn utc_rfc3339_now() -> String {
    let secs_f = pinned::now_secs();
    let whole_secs = secs_f.floor() as i64;
    let micros = ((secs_f - (whole_secs as f64)) * 1_000_000.0).round() as u32;
    let dt = DateTime::from_timestamp(whole_secs, micros.min(999_999) * 1_000)
        .unwrap_or(DateTime::UNIX_EPOCH);
    if micros == 0 {
        dt.format("%Y-%m-%dT%H:%M:%SZ").to_string()
    } else {
        dt.format("%Y-%m-%dT%H:%M:%S.%6fZ").to_string()
    }
}

/// Port of `build_auth_dot_json` (`codex_auth/oauth.py:178`).
pub fn build_auth_dot_json(
    tokens: Value,
    api_key: Option<String>,
    last_refresh: Option<String>,
) -> Result<Value, String> {
    let Value::Object(map) = tokens else {
        return Err("TypeError: tokens value is not a mapping".to_string());
    };

    let Some(id_token_val) = map.get("id_token") else {
        return Err("KeyError: missing required token field".to_string());
    };
    let Some(access_token_val) = map.get("access_token") else {
        return Err("KeyError: missing required token field".to_string());
    };
    let Some(refresh_token_val) = map.get("refresh_token") else {
        return Err("KeyError: missing required token field".to_string());
    };

    let Value::String(id_token_str) = id_token_val else {
        return Err("AttributeError: id_token must be a string".to_string());
    };
    let account_id = account_id_from_str(id_token_str);
    let refresh_ts = last_refresh.unwrap_or_else(utc_rfc3339_now);

    Ok(json!({
        "OPENAI_API_KEY": api_key,
        "tokens": {
            "id_token": id_token_val,
            "access_token": access_token_val,
            "refresh_token": refresh_token_val,
            "account_id": account_id,
        },
        "last_refresh": refresh_ts,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extracts_jwt_account_id_and_builds_auth_json() {
        let payload = URL_SAFE_NO_PAD
            .encode(br#"{"https://api.openai.com/auth":{"chatgpt_account_id":"acc_987"}}"#);
        let jwt = format!("eyJhbGciOiJSUzI1NiJ9.{payload}.sig");
        assert_eq!(
            extract_account_id(jwt.clone()).unwrap().as_deref(),
            Some("acc_987")
        );
        let doc = build_auth_dot_json(
            json!({
                "id_token": jwt,
                "access_token": "at_1",
                "refresh_token": "rt_1",
            }),
            Some("sk-test".to_string()),
            Some("2026-01-01T00:00:00Z".to_string()),
        )
        .unwrap();
        assert_eq!(doc["tokens"]["account_id"], "acc_987");
        assert_eq!(doc["OPENAI_API_KEY"], "sk-test");
    }
}
