//! Python bindings for `payment_link.py`: generated from the signatures in `port.rs` by rust-anything.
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

fn replace_stripe_host_inner(url: String) -> Result<String, String> {
    let out = port::replace_stripe_host(url)?;
    Ok(out)
}

/// `replace_stripe_host`.
#[pyfunction]
#[pyo3(name = "replace_stripe_host", signature = (url))]
fn replace_stripe_host(url: String) -> PyResult<String> {
    replace_stripe_host_inner(url).map_err(error)
}

fn extract_cs_session_id_inner(payment_url: String) -> Result<Option<String>, String> {
    let out = port::extract_cs_session_id(payment_url)?;
    Ok(out)
}

/// `extract_cs_session_id`.
#[pyfunction]
#[pyo3(name = "extract_cs_session_id", signature = (payment_url))]
fn extract_cs_session_id(payment_url: String) -> PyResult<Option<String>> {
    extract_cs_session_id_inner(payment_url).map_err(error)
}

fn is_midtrans_url_inner(value: String) -> Result<bool, String> {
    let out = port::is_midtrans_url(value)?;
    Ok(out)
}

/// `is_midtrans_url`.
#[pyfunction]
#[pyo3(name = "is_midtrans_url", signature = (value))]
fn is_midtrans_url(value: String) -> PyResult<bool> {
    is_midtrans_url_inner(value).map_err(error)
}

fn summarize_stripe_error_inner(body: String) -> Result<String, String> {
    let out = port::summarize_stripe_error(body)?;
    Ok(out)
}

/// `summarize_stripe_error`.
#[pyfunction]
#[pyo3(name = "summarize_stripe_error", signature = (body))]
fn summarize_stripe_error(body: String) -> PyResult<String> {
    summarize_stripe_error_inner(body).map_err(error)
}

#[pymodule]
#[pyo3(name = "_native")]
fn native_module(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(replace_stripe_host, m)?)?;
    m.add_function(wrap_pyfunction!(extract_cs_session_id, m)?)?;
    m.add_function(wrap_pyfunction!(is_midtrans_url, m)?)?;
    m.add_function(wrap_pyfunction!(summarize_stripe_error, m)?)?;
    Ok(())
}
