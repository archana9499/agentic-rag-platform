from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="APP_",
        env_file=BACKEND_ROOT / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
    storage_dir: Path = BACKEND_ROOT / "data"
    max_upload_bytes: int = Field(default=50 * 1024 * 1024, gt=0)
    max_pdf_pages: int | None = Field(default=None, ge=1)
    public_demo: bool = False
    demo_origin: str | None = None
    demo_live_ai: bool = False
    demo_daily_budget_usd: float = Field(default=0.50, gt=0, le=100, allow_inf_nan=False)
    demo_session_ai_limit: int = Field(default=20, ge=1, le=20)
    demo_ip_ai_limit: int = Field(default=16, ge=1, le=1000)
    demo_session_limit: int = Field(default=50, ge=1, le=1000)
    demo_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    static_dir: Path | None = None
    chunk_size: int = Field(default=1000, gt=0)
    chunk_overlap: int = Field(default=150, ge=0)
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_revision: str = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
    embedding_dimensions: int = Field(default=384, gt=0)
    embedding_device: str = "cpu"
    embedding_batch_size: int = Field(default=32, ge=1, le=256)
    qdrant_url: str = "http://localhost:6333"
    qdrant_collection: str = Field(default="knowledge_chunks", pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    experiment_index: dict | None = None
    search_top_k: int = Field(default=5, ge=1, le=100)
    search_score_threshold: float = Field(default=0.25, ge=-1, le=1, allow_inf_nan=False)
    openai_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("OPENAI_API_KEY", "APP_OPENAI_API_KEY", "openai_api_key"),
    )
    llm_model: str = Field(default="gpt-4.1-mini", min_length=1)
    llm_temperature: float | None = Field(default=None, ge=0, le=2)
    llm_max_output_tokens: int = Field(default=700, ge=16, le=4096)
    llm_timeout_seconds: float = Field(default=20, gt=0, le=120)
    llm_retries: int = Field(default=2, ge=0, le=4)
    chat_top_k: int = Field(default=8, ge=1, le=100)
    chat_score_threshold: float = Field(default=0.25, ge=-1, le=1)
    chat_context_tokens: int = Field(default=12000, ge=1, le=64000)
    agent_max_turns: int = Field(default=6, ge=1, le=12)
    agent_max_tool_calls: int = Field(default=10, ge=1, le=20)
    agent_tool_timeout_seconds: float = Field(default=12, gt=0, le=60)
    agent_timeout_seconds: float = Field(default=90, gt=0, le=300)
    langfuse_enabled: bool = False
    langfuse_public_key: str | None = Field(default=None, validation_alias="LANGFUSE_PUBLIC_KEY")
    langfuse_secret_key: SecretStr | None = Field(default=None, validation_alias="LANGFUSE_SECRET_KEY")
    langfuse_base_url: str = Field(default="https://cloud.langfuse.com", validation_alias="LANGFUSE_BASE_URL")

    @model_validator(mode="after")
    def validate_overlap(self) -> "Settings":
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("APP_CHUNK_OVERLAP must be smaller than APP_CHUNK_SIZE")
        return self
