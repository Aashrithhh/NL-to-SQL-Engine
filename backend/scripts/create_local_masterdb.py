"""Create a LOCAL master DB on .\\SQL2025 that mirrors the shape of the remote
SIT_MasterDB tenant-routing tables the app uses.

The app resolves a tenant DB via (see app/tenant_db.fetch_connection_string_for_row_id):

    SELECT cpc.ConnectionString
    FROM   Client.ClientProject cp
    JOIN   Client.ClientProjectConnection cpc ON cpc.ProjectId = cp.Id
    WHERE  cp.RowId = ?

This script creates a local `MasterDB` with the `Client.ClientProject` and
`Client.ClientProjectConnection` tables (faithful column shape) and seeds exactly
two local rows — one for ProjectDB, one for ProjectDB_1. The seed connection
strings are derived from the working local DATABASE_URL by swapping the catalog,
so they use the same driver/auth that already connects.

LOCAL ONLY. Reads DATABASE_URL from backend/.env. Does NOT touch the remote
SIT master and does NOT copy any remote tenant rows/secrets. Idempotent.

Run from backend/:  ..\\env\\Scripts\\python.exe scripts\\create_local_masterdb.py
"""
from __future__ import annotations

import os
import re
import sys

import pyodbc

# Stable, human-readable GUIDs so routing + tests are deterministic.
ROWID_PROJECTDB = "11111111-1111-1111-1111-111111111111"
ROWID_PROJECTDB1 = "22222222-2222-2222-2222-222222222222"
LOCAL_MASTER_DB = "MasterDB"

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read_env(key: str) -> str | None:
    path = os.path.join(_BACKEND_DIR, ".env")
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


_DB_TOKEN_RE = re.compile(r"(Database|Initial\s+Catalog)\s*=\s*[^;]+", re.IGNORECASE)


def swap_catalog(connection_string: str, new_catalog: str) -> str:
    """Return the connection string with its Database/Initial Catalog set to new_catalog."""
    if _DB_TOKEN_RE.search(connection_string):
        return _DB_TOKEN_RE.sub(f"Database={new_catalog}", connection_string, count=1)
    sep = "" if connection_string.strip().endswith(";") or not connection_string.strip() else ";"
    return f"{connection_string}{sep}Database={new_catalog};"


def redact(cs: str) -> str:
    out = []
    for seg in cs.split(";"):
        if not seg.strip():
            continue
        k = seg.split("=", 1)[0].strip().lower()
        out.append(seg.split("=", 1)[0] + "=***" if k in ("pwd", "password", "uid", "user id", "user") else seg)
    return ";".join(out)


DDL = """
IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = 'Client')
    EXEC('CREATE SCHEMA [Client]');

IF OBJECT_ID('Client.ClientProjectConnection', 'U') IS NOT NULL
    DROP TABLE [Client].[ClientProjectConnection];
IF OBJECT_ID('Client.ClientProject', 'U') IS NOT NULL
    DROP TABLE [Client].[ClientProject];

CREATE TABLE [Client].[ClientProject](
    [Id]                          BIGINT            NOT NULL CONSTRAINT [PK_ClientProject] PRIMARY KEY,
    [RowId]                       UNIQUEIDENTIFIER  NOT NULL,
    [CreatedOn]                   DATETIME2         NOT NULL CONSTRAINT [DF_CP_CreatedOn] DEFAULT SYSUTCDATETIME(),
    [CreatedById]                 BIGINT            NOT NULL CONSTRAINT [DF_CP_CreatedById] DEFAULT 0,
    [CreatedBy]                   NVARCHAR(MAX)     NOT NULL CONSTRAINT [DF_CP_CreatedBy] DEFAULT N'local',
    [ModifiedOn]                  DATETIME2         NOT NULL CONSTRAINT [DF_CP_ModifiedOn] DEFAULT SYSUTCDATETIME(),
    [ModifiedById]                BIGINT            NOT NULL CONSTRAINT [DF_CP_ModifiedById] DEFAULT 0,
    [ModifiedBy]                  NVARCHAR(MAX)     NOT NULL CONSTRAINT [DF_CP_ModifiedBy] DEFAULT N'local',
    [IsActive]                    BIT               NOT NULL CONSTRAINT [DF_CP_IsActive] DEFAULT 1,
    [IsDeleted]                   BIT               NOT NULL CONSTRAINT [DF_CP_IsDeleted] DEFAULT 0,
    [ClientId]                    BIGINT            NOT NULL,
    [Name]                        NVARCHAR(200)     NOT NULL,
    [IsEmailNotificationEnabled]  BIT               NOT NULL CONSTRAINT [DF_CP_Email] DEFAULT 0,
    [Description]                 NVARCHAR(1000)    NULL,
    [ProjectAuditResponsibilityId] BIGINT           NOT NULL CONSTRAINT [DF_CP_AuditResp] DEFAULT 0,
    [ProjectRiskAreaId]           BIGINT            NOT NULL CONSTRAINT [DF_CP_RiskArea] DEFAULT 0,
    [ProjectCountryId]            BIGINT            NULL,
    [ProjectUnitId]               BIGINT            NULL,
    [ProjectDepartmentId]         BIGINT            NULL,
    [StartDate]                   DATE              NOT NULL CONSTRAINT [DF_CP_StartDate] DEFAULT ('2026-01-01'),
    [EndDate]                     DATE              NULL,
    [ProjectStatusId]             BIGINT            NOT NULL CONSTRAINT [DF_CP_StatusId] DEFAULT 1,
    [NotificationId]              NVARCHAR(1000)    NULL
);

CREATE TABLE [Client].[ClientProjectConnection](
    [Id]                BIGINT           NOT NULL CONSTRAINT [PK_ClientProjectConnection] PRIMARY KEY,
    [RowId]             UNIQUEIDENTIFIER NOT NULL,
    [CreatedOn]         DATETIME2        NOT NULL CONSTRAINT [DF_CPC_CreatedOn] DEFAULT SYSUTCDATETIME(),
    [CreatedById]       BIGINT           NOT NULL CONSTRAINT [DF_CPC_CreatedById] DEFAULT 0,
    [CreatedBy]         NVARCHAR(MAX)    NOT NULL CONSTRAINT [DF_CPC_CreatedBy] DEFAULT N'local',
    [ModifiedOn]        DATETIME2        NOT NULL CONSTRAINT [DF_CPC_ModifiedOn] DEFAULT SYSUTCDATETIME(),
    [ModifiedById]      BIGINT           NOT NULL CONSTRAINT [DF_CPC_ModifiedById] DEFAULT 0,
    [ModifiedBy]        NVARCHAR(MAX)    NOT NULL CONSTRAINT [DF_CPC_ModifiedBy] DEFAULT N'local',
    [IsActive]          BIT              NOT NULL CONSTRAINT [DF_CPC_IsActive] DEFAULT 1,
    [IsDeleted]         BIT              NOT NULL CONSTRAINT [DF_CPC_IsDeleted] DEFAULT 0,
    [ClientId]          BIGINT           NOT NULL,
    [ProjectId]         BIGINT           NOT NULL CONSTRAINT [FK_CPC_Project] REFERENCES [Client].[ClientProject]([Id]),
    [ProjectStatusId]   BIGINT           NOT NULL CONSTRAINT [DF_CPC_StatusId] DEFAULT 1,
    [ExecutionPath]     NVARCHAR(1000)   NOT NULL CONSTRAINT [DF_CPC_ExecPath] DEFAULT N'local',
    [ProjectDbName]     NVARCHAR(100)    NOT NULL,
    [ConnectionString]  NVARCHAR(1000)   NOT NULL,
    [RetryCount]        BIGINT           NOT NULL CONSTRAINT [DF_CPC_RetryCount] DEFAULT 0,
    [ErrorMessage]      NVARCHAR(4000)   NULL
);
"""


def main() -> int:
    database_url = _read_env("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL not set in backend/.env"); return 1

    cs_projectdb = swap_catalog(database_url, "ProjectDB")
    cs_projectdb1 = swap_catalog(database_url, "ProjectDB_1")
    print("Seed connection strings (redacted):")
    print("  ProjectDB   ->", redact(cs_projectdb))
    print("  ProjectDB_1 ->", redact(cs_projectdb1))

    # 1) Create the MasterDB database (autocommit; CREATE DATABASE can't be in a txn).
    server_cs = swap_catalog(database_url, "master")
    srv = pyodbc.connect(server_cs, autocommit=True, timeout=10)
    try:
        cur = srv.cursor()
        cur.execute(
            f"IF DB_ID(N'{LOCAL_MASTER_DB}') IS NULL "
            f"EXEC('CREATE DATABASE [{LOCAL_MASTER_DB}]');"
        )
        print(f"Database [{LOCAL_MASTER_DB}] ensured.")
    finally:
        srv.close()

    # 2) Build tables + seed inside MasterDB.
    master_cs = swap_catalog(database_url, LOCAL_MASTER_DB)
    conn = pyodbc.connect(master_cs, autocommit=False, timeout=10)
    try:
        cur = conn.cursor()
        for batch in DDL.split(";\n\n"):
            stmt = batch.strip()
            if stmt:
                cur.execute(stmt)
        # Seed two clients. Id/RowId/Name/ClientId explicit; rest via defaults.
        cur.execute(
            "INSERT INTO [Client].[ClientProject] (Id, RowId, ClientId, Name, Description) "
            "VALUES (?, ?, ?, ?, ?)",
            1, ROWID_PROJECTDB, 1, "ProjectDB", "Local ProjectDB catalog on .\\SQL2025",
        )
        cur.execute(
            "INSERT INTO [Client].[ClientProject] (Id, RowId, ClientId, Name, Description) "
            "VALUES (?, ?, ?, ?, ?)",
            2, ROWID_PROJECTDB1, 2, "ProjectDB_1", "Local ProjectDB_1 catalog on .\\SQL2025",
        )
        cur.execute(
            "INSERT INTO [Client].[ClientProjectConnection] "
            "(Id, RowId, ClientId, ProjectId, ProjectDbName, ConnectionString) VALUES (?, ?, ?, ?, ?, ?)",
            1, ROWID_PROJECTDB, 1, 1, "ProjectDB", cs_projectdb,
        )
        cur.execute(
            "INSERT INTO [Client].[ClientProjectConnection] "
            "(Id, RowId, ClientId, ProjectId, ProjectDbName, ConnectionString) VALUES (?, ?, ?, ?, ?, ?)",
            2, ROWID_PROJECTDB1, 2, 2, "ProjectDB_1", cs_projectdb1,
        )
        conn.commit()
        print("Seeded 2 clients (ProjectDB, ProjectDB_1).")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    # 3) Verify the exact app query resolves both RowIds.
    print("\nVerifying app resolution query against local MasterDB:")
    conn = pyodbc.connect(master_cs, timeout=10)
    try:
        cur = conn.cursor()
        for label, rid in (("ProjectDB", ROWID_PROJECTDB), ("ProjectDB_1", ROWID_PROJECTDB1)):
            cur.execute(
                "SELECT cp.Name, cpc.ProjectDbName, cpc.ConnectionString "
                "FROM [Client].[ClientProject] cp "
                "JOIN [Client].[ClientProjectConnection] cpc ON cpc.ProjectId = cp.Id "
                "WHERE cp.RowId = ?",
                rid,
            )
            row = cur.fetchone()
            ok = row is not None
            print(f"  RowId {rid} ({label}): {'OK' if ok else 'MISSING'}"
                  + (f" -> Name={row[0]} Db={row[1]}" if ok else ""))
    finally:
        conn.close()

    print(f"\nDONE. Point MASTER_DATABASE_URL at {LOCAL_MASTER_DB} and set FORCE_LOCAL_DB=false.")
    print(f"  ProjectDB   RowId = {ROWID_PROJECTDB}")
    print(f"  ProjectDB_1 RowId = {ROWID_PROJECTDB1}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
