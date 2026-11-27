//! The Rust port of `coupon_check.py`.

#![forbid(unsafe_code)]

#[inline]
fn is_py_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

#[inline]
fn infer_campaign_discount_pct(
    campaign_id: Option<&str>,
    discount_pct: Option<i64>,
) -> Option<i64> {
    if let Some(pct) = discount_pct
        && (1..=100).contains(&pct)
    {
        return Some(pct);
    }
    let cid = campaign_id?.trim_matches(is_py_space);
    if cid.is_empty() {
        return None;
    }
    let lower = cid.to_ascii_lowercase();
    let bytes = lower.as_bytes();
    // Match `(^|[-_])(\d{1,3})[-_]pct[-_]off($|[-_])`
    let mut i = 0;
    while i < bytes.len() {
        let boundary_ok = i == 0 || bytes[i - 1] == b'-' || bytes[i - 1] == b'_';
        if boundary_ok && bytes[i].is_ascii_digit() {
            let mut j = i;
            while j < bytes.len() && j - i < 3 && bytes[j].is_ascii_digit() {
                j += 1;
            }
            if j < bytes.len() && (bytes[j] == b'-' || bytes[j] == b'_') {
                let rest = &lower[j + 1..];
                if let Some(after_pct) = rest.strip_prefix("pct")
                    && (after_pct.starts_with("-off") || after_pct.starts_with("_off"))
                {
                    let tail = &after_pct[4..];
                    if tail.is_empty() || tail.starts_with('-') || tail.starts_with('_') {
                        if let Ok(pct) = lower[i..j].parse::<i64>()
                            && (1..=100).contains(&pct)
                        {
                            return Some(pct);
                        }
                    }
                }
            }
        }
        i += 1;
    }
    if lower.contains("free") {
        return Some(100);
    }
    None
}

/// Port of `build_coupon_badges` (`coupon_check.py`).
pub fn build_coupon_badges(
    plus_eligible: bool,
    team_eligible: bool,
    amount_due: Option<i64>,
    methods: Option<Vec<String>>,
    campaign_id: String,
    discount_pct: Option<i64>,
) -> Result<Vec<String>, String> {
    const M_MOMO: u16 = 1 << 0;
    const M_APPLE: u16 = 1 << 1;
    const M_GPAY: u16 = 1 << 2;
    const M_CARD: u16 = 1 << 3;
    const M_LINK: u16 = 1 << 4;
    const M_GOPAY: u16 = 1 << 5;
    const M_PAYPAL: u16 = 1 << 6;
    const M_UPI: u16 = 1 << 7;

    let mut mask: u16 = 0;
    if let Some(items) = methods {
        for item in items {
            let trimmed = item.trim_matches(is_py_space);
            if trimmed.is_empty() {
                continue;
            }
            let lowered;
            let key: &str = if trimmed.is_ascii() {
                trimmed
            } else {
                lowered = trimmed.to_lowercase();
                &lowered
            };
            if key.eq_ignore_ascii_case("momo") {
                mask |= M_MOMO;
            } else if key.eq_ignore_ascii_case("apple_pay") {
                mask |= M_APPLE;
            } else if key.eq_ignore_ascii_case("google_pay") || key.eq_ignore_ascii_case("gpay") {
                mask |= M_GPAY;
            } else if key.eq_ignore_ascii_case("card") {
                mask |= M_CARD;
            } else if key.eq_ignore_ascii_case("link") {
                mask |= M_LINK;
            } else if key.eq_ignore_ascii_case("gopay") {
                mask |= M_GOPAY;
            } else if key.eq_ignore_ascii_case("paypal") {
                mask |= M_PAYPAL;
            } else if key.eq_ignore_ascii_case("upi") {
                mask |= M_UPI;
            }
        }
    }

    let inferred_pct = infer_campaign_discount_pct(Some(campaign_id.as_str()), discount_pct);
    let is_partial_discount =
        matches!(inferred_pct, Some(1..=99)) || matches!(amount_due, Some(amt) if amt > 0);
    let is_zero_trial =
        plus_eligible && !is_partial_discount && matches!(amount_due, None | Some(0));
    let mut badges: Vec<String> = Vec::with_capacity(6);
    let mut has_momo_trial = false;

    if is_zero_trial {
        if mask & M_MOMO != 0 {
            badges.push("momo_trial".to_string()); // recorded-literal: badge id from coupon_check.py
            has_momo_trial = true;
        } else {
            badges.push("trial_0d".to_string()); // recorded-literal: badge id from coupon_check.py
        }
    } else if plus_eligible
        && let Some(pct) = inferred_pct
        && (1..=99).contains(&pct)
    {
        badges.push(format!("plus_{pct}_off"));
    }

    if (mask & M_APPLE != 0) && !has_momo_trial {
        badges.push("apple_pay".to_string()); // recorded-literal: badge id from coupon_check.py
    }
    if (mask & M_GPAY != 0) && !has_momo_trial {
        badges.push("gpay".to_string());
    }
    if (mask & M_CARD != 0) && !has_momo_trial {
        badges.push("card".to_string());
    }
    if (mask & M_LINK != 0) && !has_momo_trial {
        badges.push("link".to_string());
    }
    if mask & M_GOPAY != 0 {
        badges.push("gopay".to_string());
    }
    if mask & M_PAYPAL != 0 {
        badges.push("paypal".to_string());
    }
    if mask & M_UPI != 0 {
        badges.push("upi".to_string());
    }
    if team_eligible {
        badges.push("team_trial".to_string()); // recorded-literal: badge id from coupon_check.py
    }

    Ok(badges)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_zero_trial_and_methods_order() {
        let b = build_coupon_badges(
            true,
            false,
            Some(0),
            Some(vec![
                "card".to_string(),
                "apple_pay".to_string(),
                "google_pay".to_string(),
                "link".to_string(),
            ]),
            String::new(),
            None,
        )
        .unwrap();
        assert_eq!(b, vec!["trial_0d", "apple_pay", "gpay", "card", "link"]);
    }

    #[test]
    fn maps_momo_trial_exclusivity() {
        let b = build_coupon_badges(
            true,
            true,
            None,
            Some(vec!["MOMO".to_string(), "card".to_string()]),
            String::new(),
            None,
        )
        .unwrap();
        assert_eq!(b, vec!["momo_trial", "team_trial"]);
    }

    #[test]
    fn maps_50_pct_off_never_trial_0d() {
        let b = build_coupon_badges(
            true,
            false,
            None,
            Some(vec![]),
            "plus-1-month-50-pct-off".to_string(),
            None,
        )
        .unwrap();
        assert_eq!(b, vec!["plus_50_off"]);
    }
}
