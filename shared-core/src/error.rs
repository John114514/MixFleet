//! Shared error type crossing FFI / JNI boundaries.
//!
//! Every error carries a stable machine `code`, a user-facing Chinese `message`
//! and a non-empty `hint` when the contract requires one. Both the C ABI and
//! JNI bridges serialize the same JSON shape: `{"code","message","hint"}`.

use serde::{Deserialize, Serialize};
use std::fmt;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CoreError {
    pub code: String,
    pub message: String,
    pub hint: String,
}

impl CoreError {
    pub fn new(code: &str, message: impl Into<String>, hint: impl Into<String>) -> Self {
        Self {
            code: code.to_string(),
            message: message.into(),
            hint: hint.into(),
        }
    }

    pub fn validation(message: impl Into<String>) -> Self {
        Self::new("validation_error", message, "")
    }

    pub fn validation_hint(message: impl Into<String>, hint: impl Into<String>) -> Self {
        Self::new("validation_error", message, hint)
    }

    pub fn render(message: impl Into<String>, hint: impl Into<String>) -> Self {
        Self::new("render_error", message, hint)
    }

    pub fn not_found(message: impl Into<String>) -> Self {
        Self::new("not_found", message, "")
    }

    pub fn internal(message: impl Into<String>) -> Self {
        Self::new("internal_error", message, "")
    }
}

impl fmt::Display for CoreError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for CoreError {}

impl From<serde_json::Error> for CoreError {
    fn from(value: serde_json::Error) -> Self {
        CoreError::internal(format!("JSON 解析失败：{value}"))
    }
}

impl From<std::io::Error> for CoreError {
    fn from(value: std::io::Error) -> Self {
        CoreError::internal(format!("文件读写失败：{value}"))
    }
}

pub type CoreResult<T> = Result<T, CoreError>;
