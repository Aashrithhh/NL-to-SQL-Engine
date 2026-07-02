from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    database_url: str = ""
    master_database_url: str = ""
    chat_database_url: str = ""
    # Migration override: when true, ignore row_id-based remote tenant routing
    # and always use the local DATABASE_URL (e.g. local SQL2025/ProjectDB).
    force_local_db: bool = False
    database_catalog: str = "CLN0002_PRJ1142"
    database_schema: str = "Analytics"
    openai_api_key: str = ""
    azure_openai_endpoint: str = ""
    azure_openai_deployment: str = "gpt-4o"
    azure_openai_api_version: str = "2024-12-01-preview"
    use_azure_openai: bool = False
    # Per-request timeout (seconds) for LLM calls, and SDK auto-retry count.
    # The OpenAI SDK defaults to 600s + 2 retries, which lets a stalled call
    # hang a synchronous /api/chat request for minutes. Keep this tight.
    openai_timeout_seconds: float = 30.0
    openai_max_retries: int = 1
    jwt_secret: str = ""
    jwt_public_key_path: str = ""
    max_rows: int = 1000
    query_timeout_seconds: int = 30
    # Connection/login timeout (seconds) for opening DB connections. Without it,
    # pyodbc.connect can hang indefinitely when a master/tenant DB is
    # unreachable, stalling the request (the DB analog of the LLM no-timeout hang).
    db_login_timeout_seconds: int = 10
    log_level: str = "INFO"
    cors_allow_origins: str = ""
    expose_sql: bool = False
    log_sql: bool = False
    chat_client_jwt: str = ""
    api_client_id: str = ""
    api_client_secret: str = ""
    access_token_ttl_seconds: int = 3600

    class Config:
        env_file = ".env"
        extra = "ignore"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
