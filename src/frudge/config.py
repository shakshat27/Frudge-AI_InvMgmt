from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (or a local .env)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    data_dir: Path = Field(Path("data"), validation_alias="FRUDGE_DATA_DIR")
    provider: Literal["ollama", "fake"] = Field("ollama", validation_alias="FRUDGE_PROVIDER")
    ollama_host: str = Field("http://127.0.0.1:11434", validation_alias="OLLAMA_HOST")
    model: str = Field("qwen3-vl:4b-instruct", validation_alias="FRUDGE_MODEL")
    # Must hold one photo, the prompt and the answer. A 1280x1280 photo is about
    # 1,600 tokens for Qwen3-VL; the answer is capped at 3,072.
    num_ctx: int = Field(8192, ge=2048, le=262_144, validation_alias="FRUDGE_NUM_CTX")
    timeout: float = Field(600, gt=0, allow_inf_nan=False, validation_alias="FRUDGE_TIMEOUT")  # seconds, per photo
    # Ollama's cloud models send photos off this machine: never without an explicit yes.
    allow_cloud: bool = Field(False, validation_alias="FRUDGE_ALLOW_CLOUD")
    # Shopping-list links. {query} is URL-encoded. Set empty to show no links.
    grocery_search_url: str = Field("https://www.zeptonow.com/search?query={query}", validation_alias="FRUDGE_GROCERY_URL")
    host: str = Field("127.0.0.1", validation_alias="FRUDGE_HOST")
    port: int = Field(8000, validation_alias="FRUDGE_PORT")

    # Reconciliation tuning (see reconcile.py).
    misses_to_remove: int = 2
    hold_below: float = 0.75

    @property
    def db_path(self) -> Path:
        return self.data_dir / "frudge.sqlite"

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "scans"
