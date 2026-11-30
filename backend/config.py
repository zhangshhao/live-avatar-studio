from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="STUDIO_", env_file=ROOT / ".env", extra="ignore")
    host: str = "127.0.0.1"
    port: int = 8765
    access_token: str = ""
    xmax_api_key: str = ""
    xmax_max_seconds: int = 8 * 3600
    allowed_origins: str = "http://127.0.0.1:8765,http://localhost:8765"
    model_cache: Path = ROOT / "models"
    data_dir: Path = ROOT / "data"
    local_files_only: bool = False
    session_max_seconds: int = 8 * 3600
    max_upload_bytes: int = 10 * 1024 * 1024

    @property
    def origins(self) -> set[str]:
        return {x.strip().rstrip("/") for x in self.allowed_origins.split(",") if x.strip()}


def configure_environment(settings: Settings) -> None:
    import os

    # Set before torch, transformers or huggingface_hub is imported.
    cache = settings.model_cache.resolve()
    os.environ["HF_HOME"] = str(cache / "huggingface")
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["DO_NOT_TRACK"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "120")
    if settings.local_files_only:
        os.environ["HF_HUB_OFFLINE"] = "1"
    cache.mkdir(parents=True, exist_ok=True)
    for part in ["references", "snapshots"]:
        (settings.data_dir / part).mkdir(parents=True, exist_ok=True)
