"""User-facing API error type shared by core and HTTP layer."""
from __future__ import annotations


class ApiError(Exception):
    def __init__(self, message: str, hint: str = "", status: int = 400, code: str = "bad_request"):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.status = status
        self.code = code

    def to_dict(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, "hint": self.hint}}
