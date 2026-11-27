//! Python bindings for `totp_helper.py`: generated from the signatures in `port.rs` by rust-anything.
//! Regenerate with `rust-anything refresh` after changing them.

#![allow(clippy::too_many_arguments)]

use pyo3::prelude::*;

pub mod port;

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

fn normalize_secret_inner(raw: String) -> Result<String, String> {
    let out = port::normalize_secret(raw)?;
    Ok(out)
}

/// `normalize_secret`.
#[pyfunction]
#[pyo3(name = "normalize_secret", signature = (raw))]
fn normalize_secret(raw: String) -> PyResult<String> {
    normalize_secret_inner(raw).map_err(error)
}

fn generate_code_inner(secret: String, at: Option<f64>) -> Result<String, String> {
    let out = port::generate_code(secret, at)?;
    Ok(out)
}

/// `generate_code`.
#[pyfunction]
#[pyo3(name = "generate_code", signature = (secret, *, at=None))]
fn generate_code(secret: String, at: Option<f64>) -> PyResult<String> {
    generate_code_inner(secret, at).map_err(error)
}

fn time_remaining_inner(at: Option<f64>) -> Result<i64, String> {
    let out = port::time_remaining(at)?;
    Ok(out)
}

/// `time_remaining`.
#[pyfunction]
#[pyo3(name = "time_remaining", signature = (*, at=None))]
fn time_remaining(at: Option<f64>) -> PyResult<i64> {
    time_remaining_inner(at).map_err(error)
}

fn provisioning_uri_inner(
    secret: String,
    account: String,
    issuer: String,
) -> Result<String, String> {
    let out = port::provisioning_uri(secret, account, issuer)?;
    Ok(out)
}

/// `provisioning_uri`.
#[pyfunction]
#[pyo3(name = "provisioning_uri", signature = (secret, *, account, issuer=String::from("ChatGPT")))]
fn provisioning_uri(secret: String, account: String, issuer: String) -> PyResult<String> {
    provisioning_uri_inner(secret, account, issuer).map_err(error)
}

fn verify_code_inner(secret: String, code: String, valid_window: i64) -> Result<bool, String> {
    let out = port::verify_code(secret, code, valid_window)?;
    Ok(out)
}

/// `verify_code`.
#[pyfunction]
#[pyo3(name = "verify_code", signature = (secret, code, *, valid_window=1))]
fn verify_code(secret: String, code: String, valid_window: i64) -> PyResult<bool> {
    verify_code_inner(secret, code, valid_window).map_err(error)
}

#[pymodule]
#[pyo3(name = "_native")]
fn native_module(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(normalize_secret, m)?)?;
    m.add_function(wrap_pyfunction!(generate_code, m)?)?;
    m.add_function(wrap_pyfunction!(time_remaining, m)?)?;
    m.add_function(wrap_pyfunction!(provisioning_uri, m)?)?;
    m.add_function(wrap_pyfunction!(verify_code, m)?)?;
    Ok(())
}
