import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from app.config import get_settings
from app.routes import chat, client_config, health, token as token_routes

settings = get_settings()

_lvl_name = (settings.log_level or "INFO").upper()
_root = logging.getLogger()
if not _root.handlers:
    logging.basicConfig(
        level=getattr(logging, _lvl_name, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
else:
    _root.setLevel(getattr(logging, _lvl_name, logging.INFO))

app = FastAPI(
    title="Vendor SQL Chat API",
    description=(
        "Natural-language analytics API over vendor data.\n\n"
        "## Authentication\n"
        "- Most `/api/*` routes require `Authorization: Bearer <JWT>` signed with "
        "`JWT_SECRET` (HS256).\n"
        "- **Machine clients:** `POST /api/auth/token` with OAuth2 "
        "`grant_type=client_credentials` and `API_CLIENT_ID` / `API_CLIENT_SECRET` "
        "to obtain a JWT (disabled until those env vars are set).\n"
        "- **PoC browser demo:** optional pre-shared JWT via `VITE_JWT` or "
        "`GET /api/chat-client-config`. External API clients should use "
        "`/api/auth/token` instead.\n\n"
        "## Quickstart (Machine Client)\n"
        "1. Request token via `POST /api/auth/token` with form fields "
        "`grant_type=client_credentials`, `client_id`, and `client_secret`.\n"
        "2. Call `POST /api/chat` with `Authorization: Bearer <access_token>` and body "
        "fields `message`, `user_id`, and optional `row_id`/`conversation_id`.\n"
        "3. List user conversations with `GET /api/chat/conversations?user_id=...`.\n"
        "4. Load thread messages with `GET /api/chat/messages?user_id=...&conversation_id=...`.\n\n"
        "## Tenant Routing\n"
        "- Send `row_id` in `/api/chat` to resolve tenant connection from master DB.\n"
        "- If `row_id` is omitted, API falls back to `DATABASE_URL`.\n\n"
        "## Conversation/User Context\n"
        "- Send `user_id` and optional `conversation_id` on chat requests.\n"
        "- `history` provides prior turns for follow-up context.\n\n"
        "## Export\n"
        "- `/api/export/csv` accepts an export token returned by `/api/chat`.\n"
        "- Export uses the same tenant context embedded in that token."
    ),
    version="0.1.0",
)


def _parse_cors_origins(raw: str) -> list[str]:
    return [origin.strip() for origin in (raw or "").split(",") if origin.strip()]


cors_origins = _parse_cors_origins(settings.cors_allow_origins)
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
app.include_router(health.router)
app.include_router(client_config.router)
app.include_router(token_routes.router)
app.include_router(chat.router)

# Static directory: in Docker it is /app/static (frontend build); locally may be missing
_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

if _STATIC_DIR.exists():
    # Serve frontend assets (js, css) under /assets
    app.mount("/assets", StaticFiles(directory=_STATIC_DIR / "assets"), name="assets")

    @app.get("/")
    def root():
        return FileResponse(_STATIC_DIR / "index.html")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        # Do not serve index.html for API, docs, or asset paths
        if (
            full_path.startswith("api/")
            or full_path == "health"
            or full_path.startswith("docs")
            or full_path.startswith("redoc")
            or full_path == "openapi.json"
            or full_path.startswith("assets/")
        ):
            raise HTTPException(status_code=404, detail="Not found")
        return FileResponse(_STATIC_DIR / "index.html")
else:

    @app.get("/")
    def root():
        return {"service": "Vendor SQL Chat API", "docs": "/docs"}
