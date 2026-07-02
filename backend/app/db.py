import pyodbc
from contextlib import contextmanager
from typing import Any

from app.config import get_settings


@contextmanager
def get_connection(database_url: str | None = None):
    s = get_settings()
    url = database_url if database_url is not None else s.database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    conn = pyodbc.connect(url, timeout=s.db_login_timeout_seconds)
    try:
        yield conn
    finally:
        conn.close()


def execute_read_only(
    sql: str,
    *,
    connection_string: str | None = None,
    max_rows: int | None = None,
    timeout_seconds: int | None = None,
) -> list[dict[str, Any]]:
    s = get_settings()
    max_rows = max_rows or s.max_rows
    timeout_seconds = timeout_seconds or s.query_timeout_seconds
    with get_connection(connection_string) as conn:
        conn.timeout = timeout_seconds
        cursor = conn.cursor()
        cursor.execute(sql)
        columns = [col[0] for col in cursor.description]
        rows = cursor.fetchmany(max_rows)
        return [dict(zip(columns, row)) for row in rows]
