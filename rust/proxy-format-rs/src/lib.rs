//! Python bindings for `web/proxy_format.py`: generated from the signatures in `port.rs` by rust-anything.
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

fn sanitize_proxy_text_inner(text: String) -> Result<String, String> {
    let out = port::sanitize_proxy_text(text)?;
    Ok(out)
}

/// `sanitize_proxy_text`.
#[pyfunction]
#[pyo3(name = "sanitize_proxy_text", signature = (text))]
fn sanitize_proxy_text(text: String) -> PyResult<String> {
    sanitize_proxy_text_inner(text).map_err(error)
}

fn gen_sid_inner(length: i64) -> Result<String, String> {
    let out = port::gen_sid(length)?;
    Ok(out)
}

/// `gen_sid`.
#[pyfunction]
#[pyo3(name = "gen_sid", signature = (length=8))]
fn gen_sid(length: i64) -> PyResult<String> {
    gen_sid_inner(length).map_err(error)
}

fn has_template_inner(line: String) -> Result<bool, String> {
    let out = port::has_template(line)?;
    Ok(out)
}

/// `has_template`.
#[pyfunction]
#[pyo3(name = "has_template", signature = (line))]
fn has_template(line: String) -> PyResult<bool> {
    has_template_inner(line).map_err(error)
}

fn materialize_proxy_inner(line: String, sid_len: i64) -> Result<String, String> {
    let out = port::materialize_proxy(line, sid_len)?;
    Ok(out)
}

/// `materialize_proxy`.
#[pyfunction]
#[pyo3(name = "materialize_proxy", signature = (line, *, sid_len=8))]
fn materialize_proxy(line: String, sid_len: i64) -> PyResult<String> {
    materialize_proxy_inner(line, sid_len).map_err(error)
}

fn mask_proxy_inner(url: Option<String>) -> Result<String, String> {
    let out = port::mask_proxy(url)?;
    Ok(out)
}

/// `mask_proxy`.
#[pyfunction]
#[pyo3(name = "mask_proxy", signature = (url))]
fn mask_proxy(url: Option<String>) -> PyResult<String> {
    mask_proxy_inner(url).map_err(error)
}

#[pymodule]
#[pyo3(name = "_native")]
fn native_module(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(sanitize_proxy_text, m)?)?;
    m.add_function(wrap_pyfunction!(gen_sid, m)?)?;
    m.add_function(wrap_pyfunction!(has_template, m)?)?;
    m.add_function(wrap_pyfunction!(materialize_proxy, m)?)?;
    m.add_function(wrap_pyfunction!(mask_proxy, m)?)?;
    Ok(())
}
