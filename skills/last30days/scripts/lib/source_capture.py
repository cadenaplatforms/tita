"""Optional public-source observer for a single dedicated Skill engine process.

Observers see original adapter responses synchronously, before display selection.
Never pass request headers, config, browser data or unvetted private responses.
The normal last30days process has no observer.
"""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import RLock
from typing import Any

Observer = Callable[[str, str, Any, dict], None]
_observer: Observer | None = None
_lock = RLock()


@contextmanager
def observe(observer: Observer) -> Iterator[None]:
    global _observer
    with _lock:
        if _observer is not None:
            raise RuntimeError("Capture already active in this engine process")
        _observer = observer
    try:
        yield
    finally:
        with _lock:
            _observer = None


def active() -> bool:
    return _observer is not None


def emit(platform: str, event: str, payload: Any, **context: Any) -> None:
    if _observer is None:
        return
    with _lock:
        if _observer is not None:
            _observer(platform, event, payload, context)
