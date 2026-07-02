"""
Public endpoint so the SPA can obtain the chat JWT at runtime (e.g. Azure Container Apps env).
Same exposure as embedding the token in the JS bundle; do not use for highly sensitive deployments.
"""
from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.config import get_settings

router = APIRouter(prefix="/api", tags=["config"])


class ChatClientConfigResponse(BaseModel):
    jwt: str = Field(
        ...,
        description="Browser chat JWT configured on the backend environment.",
    )


@router.get(
    "/chat-client-config",
    summary="Get browser chat JWT config",
    description=(
        "Returns the configured browser chat JWT value used by SPA clients. "
        "Intended for deployments where the token is provided at runtime."
    ),
    response_model=ChatClientConfigResponse,
)
def chat_client_config():
    s = get_settings()
    jwt_value = (s.chat_client_jwt or "").strip()
    return {"jwt": jwt_value}

