from __future__ import annotations

from typing import Any


class UpstreamMcpError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        http_status: int = 502,
        unknown_outcome: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.http_status = http_status
        self.unknown_outcome = unknown_outcome
        self.metadata = dict(metadata or {})

    def as_detail(self) -> dict[str, Any]:
        detail = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "unknown_outcome": self.unknown_outcome,
        }
        if self.metadata:
            detail["metadata"] = self.metadata
        return detail
