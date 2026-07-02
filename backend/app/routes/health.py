from fastapi import APIRouter
from pydantic import BaseModel, Field

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str = Field(..., examples=["ok"])


@router.get(
    "/health",
    summary="Health check",
    description="Simple liveness endpoint for container/platform probes.",
    response_model=HealthResponse,
)
def health():
    return {"status": "ok"}
