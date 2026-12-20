from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (or a local .env)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    data_dir: Path = Field(Path("data"), validation_alias="FRUDGE_DATA_DIR")
    # Offline by default: a key on its own never turns on paid calls.
    provider: Literal["fake", "gemini"] = Field("fake", validation_alias="FRUDGE_PROVIDER")
    google_api_key: str | None = Field(None, validation_alias=AliasChoices("GOOGLE_API_KEY", "GEMINI_API_KEY"))
    model: str = Field("gemini-3.5-flash-lite", validation_alias="FRUDGE_MODEL")
    # Shopping-list links. {query} is URL-encoded. Set empty to show no links.
    grocery_search_url: str = Field("https://www.zeptonow.com/search?query={query}", validation_alias="FRUDGE_GROCERY_URL")
    host: str = Field("127.0.0.1", validation_alias="FRUDGE_HOST")
    port: int = Field(8000, validation_alias="FRUDGE_PORT")

    # Reconciliation tuning (see reconcile.py).
    misses_to_remove: int = 2
    confirm_confidence: float = 0.75

    @property
    def db_path(self) -> Path:
        return self.data_dir / "frudge.sqlite"

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "scans"
