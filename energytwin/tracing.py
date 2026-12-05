"""Thin wrapper around the Langfuse SDK.

Every agent step, SQL query, Timestral call and power-flow check goes through `span()`.
Without Langfuse keys everything here is a no-op, so the pipeline still runs offline.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any, Iterator

from .config import get_settings

log = logging.getLogger("energytwin.tracing")

_client: Any = None
_client_failed = False


def client() -> Any:
    """Return the Langfuse client, or None when keys are missing or the SDK fails to start."""
    global _client, _client_failed
    if _client is not None or _client_failed:
        return _client
    settings = get_settings()
    if not settings.langfuse_enabled:
        _client_failed = True
        return None
    try:
        from langfuse import get_client

        _client = get_client()
    except Exception as exc:  # pragma: no cover - depends on the environment
        log.warning("Langfuse disabled: %s", exc)
        _client_failed = True
    return _client


class _NoopSpan:
    def update(self, **_: Any) -> None:
        return None


@contextlib.contextmanager
def span(name: str, as_type: str = "span", **kwargs: Any) -> Iterator[Any]:
    """Open a Langfuse observation (`as_type` is "span" or "generation"); yields an object with `.update()`."""
    lf = client()
    if lf is None:
        yield _NoopSpan()
        return
    try:
        manager = lf.start_as_current_observation(as_type=as_type, name=name, **kwargs)
    except Exception as exc:  # pragma: no cover
        log.warning("Langfuse span %s failed: %s", name, exc)
        yield _NoopSpan()
        return
    with manager as observation:
        yield observation


@contextlib.contextmanager
def trace(name: str, session_id: str | None = None, metadata: dict | None = None, **kwargs: Any) -> Iterator[Any]:
    """Root span of one agent run. Sets the trace name and session for everything inside it."""
    lf = client()
    if lf is None:
        yield _NoopSpan()
        return
    try:
        from langfuse import propagate_attributes

        attributes = contextlib.ExitStack()
        attrs: dict[str, Any] = {"trace_name": name}
        if session_id:
            attrs["session_id"] = session_id
        if metadata:
            attrs["metadata"] = {k: str(v) for k, v in metadata.items()}
        attributes.enter_context(propagate_attributes(**attrs))
    except Exception as exc:  # pragma: no cover
        log.warning("Langfuse attributes not set: %s", exc)
        attributes = contextlib.ExitStack()
    with attributes, span(name, **kwargs) as root:
        try:
            if hasattr(lf, "set_current_trace_as_public"):
                lf.set_current_trace_as_public()
        except Exception as exc:  # pragma: no cover
            log.warning("Langfuse set_current_trace_as_public failed: %s", exc)
        yield root


def current_trace_id() -> str:
    lf = client()
    if lf is None:
        return ""
    try:
        return lf.get_current_trace_id() or ""
    except Exception:  # pragma: no cover
        return ""


def trace_url(trace_id: str) -> str | None:
    lf = client()
    if lf is None or not trace_id:
        return None
    try:
        return lf.get_trace_url(trace_id=trace_id)
    except Exception:
        return None


def score_trace(name: str, value: float, comment: str | None = None) -> None:
    """Attach a numeric evaluation score to the current trace."""
    lf = client()
    if lf is None:
        return
    try:
        lf.score_current_trace(name=name, value=float(value), data_type="NUMERIC", comment=comment)
    except Exception as exc:  # pragma: no cover
        log.warning("Langfuse score %s failed: %s", name, exc)


def flush() -> None:
    lf = client()
    if lf is None:
        return
    try:
        lf.flush()
    except Exception as exc:  # pragma: no cover
        log.warning("Langfuse flush failed: %s", exc)
