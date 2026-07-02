"""
Tenant database resolution: master DB RowId lookup, catalog from connection string.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

import pyodbc

from app.config import get_settings

_INITIAL_CATALOG_RE = re.compile(
    r"(?:^|;)\s*Initial\s+Catalog\s*=\s*([^;]+)",
    re.IGNORECASE,
)
_DATABASE_RE = re.compile(
    r"(?:^|;)\s*Database\s*=\s*([^;]+)",
    re.IGNORECASE,
)

_DRIVER_RE = re.compile(r"(?:^|;)\s*Driver\s*=", re.IGNORECASE)


def _canonical_cs_key(key: str) -> str:
    collapsed = re.sub(r"\s+", "", key.strip().lower())
    aliases = {
        "datasource": "server",
        "address": "server",
        "server": "server",
        "initialcatalog": "database",
        "database": "database",
        "userid": "uid",
        "user": "uid",
        "uid": "uid",
        "password": "pwd",
        "pwd": "pwd",
        "trustservercertificate": "trustservercertificate",
        "encrypt": "encrypt",
    }
    return aliases.get(collapsed, collapsed)


def _parse_semicolon_kv(connection_string: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for segment in connection_string.split(";"):
        segment = segment.strip()
        if not segment or "=" not in segment:
            continue
        k, _, v = segment.partition("=")
        ck = _canonical_cs_key(k)
        out[ck] = v.strip()
    return out


def _bool_to_odbc_yes_no(val: str) -> str:
    v = val.strip().lower()
    if v in ("true", "yes", "1"):
        return "yes"
    if v in ("false", "no", "0"):
        return "no"
    return val


def normalize_ado_net_to_pyodbc_odbc(connection_string: str) -> str:
    """
    ClientProjectConnection often stores SqlClient-style strings
    (Data Source=..., User ID=...) without an ODBC Driver clause. pyodbc
    on Linux requires e.g. Driver={{ODBC Driver 18 for SQL Server}}.

    The **Server** value is taken verbatim from Data Source / Server (including
    ``host,port``, ``host\\instance``, or ``tcp:host,port``). Nothing in this
    function appends ``,1433``; if the stored string has no port, the ODBC
    driver uses its default (typically 1433).

    SqlClient keys that are not mapped below are passed through so admins can
    control timeouts, failover, etc., from the table.
    """
    raw = (connection_string or "").strip()
    if not raw or _DRIVER_RE.search(raw):
        return raw
    kv = _parse_semicolon_kv(raw)
    server = kv.get("server")
    if not server:
        return raw

    consumed: set[str] = {
        "server",
        "database",
        "uid",
        "pwd",
        "trustservercertificate",
        "encrypt",
    }

    # SqlClient "Connection Timeout" / "Connect Timeout" → ODBC login timeout (seconds).
    odbc_extra_key: dict[str, str] = {
        "connectiontimeout": "LoginTimeout",
        "connecttimeout": "LoginTimeout",
        "logintimeout": "LoginTimeout",
        "applicationintent": "ApplicationIntent",
        "multisubnetfailover": "MultiSubnetFailover",
        "hostnameincertificate": "HostNameInCertificate",
        "failoverpartner": "Failover Partner",
        "applicationname": "AppName",
        "workstationid": "WSID",
    }

    parts: list[str] = [
        "Driver={ODBC Driver 18 for SQL Server}",
        f"Server={server}",
    ]
    database = kv.get("database")
    if database:
        parts.append(f"Database={database}")
    if "uid" in kv:
        parts.append(f"Uid={kv['uid']}")
    if "pwd" in kv:
        parts.append(f"Pwd={kv['pwd']}")
    if "trustservercertificate" in kv:
        yn = _bool_to_odbc_yes_no(kv["trustservercertificate"])
        parts.append(f"TrustServerCertificate={yn}")
    if "encrypt" in kv:
        yn = _bool_to_odbc_yes_no(kv["encrypt"])
        parts.append(f"Encrypt={yn}")

    for ck, val in sorted(kv.items()):
        if ck in consumed:
            continue
        if ck in odbc_extra_key:
            parts.append(f"{odbc_extra_key[ck]}={val}")
            continue
        # Skip SqlClient-only noise
        if ck in ("persistsecurityinfo", "pooling", "multipleactiveresultsets"):
            continue
        # Pass through anything else (best-effort; ODBC keyword case-insensitive)
        parts.append(f"{ck}={val}")

    return ";".join(parts) + ";"


@dataclass(frozen=True)
class TenantSqlContext:
    """Connection string and logical catalog/schema for prompts and validation."""

    connection_string: str
    catalog: str
    schema: str


@dataclass(frozen=True)
class ClientInfo:
    """A routable client/project from the master DB (for question-based routing)."""

    row_id: str
    name: str
    description: str | None


def parse_initial_catalog(connection_string: str) -> str | None:
    """Return database name from ODBC connection string, or None."""
    for rx in (_INITIAL_CATALOG_RE, _DATABASE_RE):
        m = rx.search(connection_string)
        if m:
            return m.group(1).strip()
    return None


def resolve_catalog(connection_string: str) -> str:
    """Catalog (database) name for SQL three-part names and allowlist."""
    parsed = parse_initial_catalog(connection_string)
    if parsed:
        return parsed
    conn = pyodbc.connect(connection_string, timeout=get_settings().db_login_timeout_seconds)
    try:
        cur = conn.cursor()
        cur.execute("SELECT DB_NAME() AS db")
        row = cur.fetchone()
        if not row or row[0] is None:
            raise RuntimeError("Could not resolve catalog: DB_NAME() returned nothing")
        return str(row[0])
    finally:
        conn.close()


def fetch_connection_string_for_row_id(row_id: UUID) -> str | None:
    """Resolve ClientProject by RowId, then load ConnectionString from ClientProjectConnection."""
    s = get_settings()
    if not s.master_database_url:
        raise RuntimeError("MASTER_DATABASE_URL is not set")
    sql = (
        "SELECT cpc.[ConnectionString] "
        "FROM [Client].[ClientProject] cp "
        "INNER JOIN [Client].[ClientProjectConnection] cpc ON cpc.[ProjectId] = cp.[Id] "
        "WHERE cp.[RowId] = ?"
    )
    conn = pyodbc.connect(s.master_database_url, timeout=s.db_login_timeout_seconds)
    try:
        cur = conn.cursor()
        cur.execute(sql, row_id)
        row = cur.fetchone()
        if not row or row[0] is None:
            return None
        return str(row[0]).strip()
    finally:
        conn.close()


def list_clients() -> list[ClientInfo]:
    """List active, connectable clients from the master DB.

    Used for question-based client routing when no explicit row_id is supplied.
    Only clients that have an active ClientProjectConnection are returned, so the
    router never selects a client the app cannot connect to.
    """
    s = get_settings()
    if not s.master_database_url:
        raise RuntimeError("MASTER_DATABASE_URL is not set")
    sql = (
        "SELECT cp.[RowId], cp.[Name], cp.[Description] "
        "FROM [Client].[ClientProject] cp "
        "INNER JOIN [Client].[ClientProjectConnection] cpc ON cpc.[ProjectId] = cp.[Id] "
        "WHERE cp.[IsActive] = 1 AND cp.[IsDeleted] = 0 "
        "AND cpc.[IsActive] = 1 AND cpc.[IsDeleted] = 0"
    )
    conn = pyodbc.connect(s.master_database_url, timeout=s.db_login_timeout_seconds)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        out: list[ClientInfo] = []
        for row in cur.fetchall():
            if row[0] is None or row[1] is None:
                continue
            out.append(
                ClientInfo(
                    row_id=str(row[0]),
                    name=str(row[1]),
                    description=str(row[2]) if row[2] is not None else None,
                )
            )
        return out
    finally:
        conn.close()


def tenant_context_for_row_id(row_id: UUID) -> TenantSqlContext:
    """Resolve tenant DB from master lookup + catalog parsing."""
    cs = fetch_connection_string_for_row_id(row_id)
    if not cs:
        raise ValueError("No ClientProjectConnection row for RowId")
    cs = normalize_ado_net_to_pyodbc_odbc(cs)
    catalog = resolve_catalog(cs)
    schema = get_settings().database_schema
    return TenantSqlContext(connection_string=cs, catalog=catalog, schema=schema)


def tenant_context_from_settings() -> TenantSqlContext:
    """Single-tenant fallback using DATABASE_URL and env catalog/schema."""
    s = get_settings()
    if not s.database_url:
        raise RuntimeError("DATABASE_URL is not set")
    return TenantSqlContext(
        connection_string=s.database_url,
        catalog=s.database_catalog,
        schema=s.database_schema,
    )
