from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass


@dataclass
class ExportContext:
    token: str
    user_sub: str
    sql: str
    question: str
    expires_at_epoch: float
    connection_string: str
    catalog: str
    schema: str
    row_id: str = ""
    user_id: str = ""


_LOCK = threading.Lock()
_EXPORTS: dict[str, ExportContext] = {}


def _purge_expired(now_epoch: float) -> None:
    expired = [k for k, v in _EXPORTS.items() if v.expires_at_epoch <= now_epoch]
    for k in expired:
        _EXPORTS.pop(k, None)


def create_export_context(
    user_sub: str,
    sql: str,
    question: str,
    *,
    connection_string: str,
    catalog: str,
    schema: str,
    row_id: str = "",
    user_id: str = "",
    ttl_seconds: int = 900,
) -> str:
    now = time.time()
    token = secrets.token_urlsafe(24)
    ctx = ExportContext(
        token=token,
        user_sub=user_sub,
        sql=sql,
        question=question,
        expires_at_epoch=now + ttl_seconds,
        connection_string=connection_string,
        catalog=catalog,
        schema=schema,
        row_id=row_id,
        user_id=user_id,
    )
    with _LOCK:
        _purge_expired(now)
        _EXPORTS[token] = ctx
    return token


def get_export_context(token: str, user_sub: str) -> ExportContext | None:
    now = time.time()
    with _LOCK:
        _purge_expired(now)
        ctx = _EXPORTS.get(token)
        if not ctx:
            return None
        if ctx.user_sub != user_sub:
            return None
        return ctx
