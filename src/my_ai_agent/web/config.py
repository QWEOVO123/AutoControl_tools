from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENT_", env_file=".env", extra="ignore")

    data_dir: Path = Path(".agent-data")
    frontend_dist: Path = Path("frontend/dist")
    port: int = Field(default=8000, ge=1, le=65535)
    allowed_hosts: list[str] = ["127.0.0.1", "localhost", "testserver"]
    public_origin: str | None = None
    cookie_secure: bool | None = None
    session_hours: int = Field(default=24, ge=1, le=168)
    max_parallel_runs: int = Field(default=2, ge=1, le=8)
    context_token_budget: int | None = Field(default=None, ge=4_096)
    context_keep_tokens: int = Field(default=16_000, ge=800, le=120_000)
    browser_channel: str | None = None
    browser_allow_local: bool = False
    mcp_servers: dict[str, str | list[str]] = Field(default_factory=dict)
    lsp_servers: dict[str, list[str]] = Field(default_factory=dict)
    plugin_modules: dict[str, str] = Field(default_factory=dict)
    elevation_broker: str | None = None
    elevation_socket: str | None = None
    elevation_origin: str | None = None
    elevation_worker_key: SecretStr | None = None

    @property
    def database_url(self) -> str:
        return "sqlite:///" + (self.data_dir.resolve() / "app.sqlite3").as_posix()
