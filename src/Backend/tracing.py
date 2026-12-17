import os
from typing import Any

from langfuse import Langfuse, propagate_attributes
from langfuse.langchain import CallbackHandler


def _enabled() -> bool:
    return (
        os.getenv("LANGFUSE_TRACING_ENABLED", "true").lower() in {"1", "true", "yes"}
        and bool(os.getenv("LANGFUSE_PUBLIC_KEY"))
        and bool(os.getenv("LANGFUSE_SECRET_KEY"))
    )


def _mask(value: Any) -> Any:
    sensitive_keys = {"password", "password_hash", "token", "api_key", "authorization", "secret"}
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if str(key).lower() in sensitive_keys else _mask(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_mask(item) for item in value]
    return value


langfuse_client = (
    Langfuse(
        public_key=os.getenv("LANGFUSE_PUBLIC_KEY"),
        secret_key=os.getenv("LANGFUSE_SECRET_KEY"),
        host=os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST"),
        environment=os.getenv("LANGFUSE_ENVIRONMENT", "development"),
        release=os.getenv("LANGFUSE_RELEASE"),
        tracing_enabled=_enabled(),
        mask=_mask,
    )
    if _enabled()
    else None
)


def attributes(
    user_id: str,
    session_id: str,
    operation: str,
):
    if not langfuse_client:
        from contextlib import nullcontext
        return nullcontext()
    return propagate_attributes(
        user_id=user_id,
        session_id=session_id,
        metadata={"operation": operation},
        tags=["sidekick", operation],
    )


def callback_handler():
    if not langfuse_client:
        return None
    trace_id = langfuse_client.get_current_trace_id()
    if not trace_id:
        return None
    return CallbackHandler(
        public_key=os.getenv("LANGFUSE_PUBLIC_KEY"),
        trace_context={"trace_id": trace_id},
    )


def shutdown() -> None:
    if langfuse_client:
        langfuse_client.flush()
        langfuse_client.shutdown()
