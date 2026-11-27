//! Python bindings for `user_agent_profile.py`: generated from the signatures in `port.rs` by rust-anything.
//! Regenerate with `rust-anything refresh` after changing them.

#![allow(clippy::too_many_arguments)]

use pyo3::prelude::*;

pub mod js;
pub mod port;
pub mod pyconv;
pub mod pynum;

#[allow(unused_imports)]
use pynum::Num;

fn error(message: String) -> PyErr {
    use pyo3::exceptions as e;
    /// `Err("Kind: text")` for a `Kind` the match below does not know: a built-in exception's name or
    /// `package.module.Class`, called with the text. None when it names no `Exception` subclass or the
    /// class cannot be made from the text alone (its constructor takes more arguments).
    fn named_error(kind: &str, text: &str) -> Option<PyErr> {
        Python::attach(|py| {
            // Each dotted part must be a Python identifier, by Python's own rules (`str.isidentifier`).
            let identifier = |part: &str| {
                pyo3::types::PyString::new(py, part)
                    .call_method0("isidentifier")
                    .and_then(|ok| ok.extract::<bool>())
                    .unwrap_or(false)
            };
            if !kind.split('.').all(identifier) {
                return None;
            }
            let (module, name) = kind.rsplit_once('.').unwrap_or(("builtins", kind));
            let class = py.import(module).ok()?.getattr(name).ok()?;
            let class = class.cast_into::<pyo3::types::PyType>().ok()?;
            if !class
                .is_subclass_of::<pyo3::exceptions::PyException>()
                .ok()?
            {
                return None;
            }
            let value = class.call1((text,)).ok()?;
            if !value.is_instance(&class).ok()? {
                return None;
            }
            Some(PyErr::from_value(value))
        })
    }
    let (kind, text) = message.split_once(": ").unwrap_or(("", message.as_str()));
    let text = text.to_string();
    match kind {
        "TypeError" => e::PyTypeError::new_err(text),
        "KeyError" => e::PyKeyError::new_err(text),
        "IndexError" => e::PyIndexError::new_err(text),
        "OverflowError" => e::PyOverflowError::new_err(text),
        "ZeroDivisionError" => e::PyZeroDivisionError::new_err(text),
        "AttributeError" => e::PyAttributeError::new_err(text),
        "RuntimeError" => e::PyRuntimeError::new_err(text),
        "NotImplementedError" => e::PyNotImplementedError::new_err(text),
        "LookupError" => e::PyLookupError::new_err(text),
        "ArithmeticError" => e::PyArithmeticError::new_err(text),
        "UnicodeError" => e::PyUnicodeError::new_err(text),
        "ValueError" => e::PyValueError::new_err(text),
        _ => named_error(kind, &text).unwrap_or_else(|| e::PyValueError::new_err(message)),
    }
}

fn sec_ch_ua_for_impersonate_inner(impersonate: Option<String>) -> Result<String, String> {
    let out = port::sec_ch_ua_for_impersonate(impersonate)?;
    Ok(out)
}

/// `sec_ch_ua_for_impersonate`.
#[pyfunction]
#[pyo3(name = "sec_ch_ua_for_impersonate", signature = (impersonate=None))]
fn sec_ch_ua_for_impersonate(impersonate: Option<String>) -> PyResult<String> {
    sec_ch_ua_for_impersonate_inner(impersonate).map_err(error)
}

fn user_agent_for_impersonate_inner(impersonate: Option<String>) -> Result<String, String> {
    let out = port::user_agent_for_impersonate(impersonate)?;
    Ok(out)
}

/// `user_agent_for_impersonate`.
#[pyfunction]
#[pyo3(name = "user_agent_for_impersonate", signature = (impersonate=None))]
fn user_agent_for_impersonate(impersonate: Option<String>) -> PyResult<String> {
    user_agent_for_impersonate_inner(impersonate).map_err(error)
}

fn high_entropy_client_hints_inner() -> Result<serde_json::Value, String> {
    let out = port::high_entropy_client_hints()?;
    Ok(out)
}

/// `high_entropy_client_hints`.
#[pyfunction]
#[pyo3(name = "high_entropy_client_hints", signature = ())]
fn high_entropy_client_hints(py: Python<'_>) -> PyResult<Py<PyAny>> {
    high_entropy_client_hints_inner()
        .map_err(error)
        .and_then(|v| crate::pyconv::ToPy::to_py(&v, py))
}

fn common_chrome_headers_inner(
    referer: String,
    impersonate: Option<String>,
) -> Result<serde_json::Value, String> {
    let out = port::common_chrome_headers(referer, impersonate)?;
    Ok(out)
}

/// `common_chrome_headers`.
#[pyfunction]
#[pyo3(name = "common_chrome_headers", signature = (*, referer=String::from("https://chatgpt.com/"), impersonate=None))]
fn common_chrome_headers(
    py: Python<'_>,
    referer: String,
    impersonate: Option<String>,
) -> PyResult<Py<PyAny>> {
    common_chrome_headers_inner(referer, impersonate)
        .map_err(error)
        .and_then(|v| crate::pyconv::ToPy::to_py(&v, py))
}

fn sentinel_navigator_payload_inner(
    device_id: Option<String>,
    impersonate: Option<String>,
    page_url: String,
) -> Result<serde_json::Value, String> {
    let out = port::sentinel_navigator_payload(device_id, impersonate, page_url)?;
    Ok(out)
}

/// `sentinel_navigator_payload`.
#[pyfunction]
#[pyo3(name = "sentinel_navigator_payload", signature = (*, device_id=None, impersonate=None, page_url=String::from("https://auth.openai.com/")))]
fn sentinel_navigator_payload(
    py: Python<'_>,
    device_id: Option<String>,
    impersonate: Option<String>,
    page_url: String,
) -> PyResult<Py<PyAny>> {
    sentinel_navigator_payload_inner(device_id, impersonate, page_url)
        .map_err(error)
        .and_then(|v| crate::pyconv::ToPy::to_py(&v, py))
}

#[pymodule]
#[pyo3(name = "_native")]
fn native_module(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(sec_ch_ua_for_impersonate, m)?)?;
    m.add_function(wrap_pyfunction!(user_agent_for_impersonate, m)?)?;
    m.add_function(wrap_pyfunction!(high_entropy_client_hints, m)?)?;
    m.add_function(wrap_pyfunction!(common_chrome_headers, m)?)?;
    m.add_function(wrap_pyfunction!(sentinel_navigator_payload, m)?)?;
    Ok(())
}
