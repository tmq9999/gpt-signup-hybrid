//! Windows Chrome 146 persona — port từ `user_agent_profile.py`.
//!
//! Single source of truth cho UA + sec-ch-ua headers. Đồng bộ với Phase
//! Python để Stripe/ChatGPT thấy cùng device persona.

#[allow(dead_code)]
pub const CHROME_MAJOR: &str = "146";
#[allow(dead_code)]
pub const CHROME_FULL: &str = "146.0.0.0";

pub const WINDOWS_USER_AGENT: &str = concat!(
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ",
    "AppleWebKit/537.36 (KHTML, like Gecko) ",
    "Chrome/146.0.0.0 Safari/537.36",
);

pub const SEC_CH_UA: &str =
    r#""Chromium";v="146", "Google Chrome";v="146", "Not(A:Brand";v="24""#;

pub const SEC_CH_UA_MOBILE: &str = "?0";
pub const SEC_CH_UA_PLATFORM: &str = r#""Windows""#;
#[allow(dead_code)]
pub const SEC_CH_UA_PLATFORM_VERSION: &str = r#""15.0.0""#;
