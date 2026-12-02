from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event
from typing import Any

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError


@dataclass(slots=True)
class BoundedWriteLeaseFence:
    ready: Event = field(default_factory=Event)
    expired: Event = field(default_factory=Event)
    finished: Event = field(default_factory=Event)
    _release: Event = field(default_factory=Event)
    _active: Event = field(default_factory=Event)
    failure: str | None = None

    def release(self) -> None:
        self._release.set()

    def is_active(self) -> bool:
        return (
            self.ready.is_set()
            and self._active.is_set()
            and not self._release.is_set()
            and not self.expired.is_set()
            and not self.finished.is_set()
        )

    def hold(
        self,
        session_factory: Callable[[], Any],
        verify: Callable[[Any], bool],
        hold_seconds: float,
    ) -> bool:
        approved = False
        try:
            if hold_seconds <= 0:
                return False
            with session_factory() as db:
                approved = verify(db) is True
                if approved and not self._release.is_set():
                    self._active.set()
                    self.ready.set()
                    if not self._release.wait(hold_seconds):
                        self.expired.set()
                return approved
        except (HTTPException, SQLAlchemyError, RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
            self.failure = type(exc).__name__
            return False
        finally:
            self._active.clear()
            self.ready.set()
            self.finished.set()
