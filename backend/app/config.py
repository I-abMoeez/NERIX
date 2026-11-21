import os
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/video_app")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
UPLOAD_DIR = os.getenv("UPLOAD_DIR", "temp_uploads")
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "generated_shorts")
TEMP_FILE_TTL_HOURS = int(os.getenv("TEMP_FILE_TTL_HOURS", "24"))


"""Settings, read from environment variables or from the .env file."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "NERIX API"
    version: str = "0.8.0"
    # Origins (websites) that are allowed to call this API from a browser.
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # --- Video uploads -------------------------------------------------------
    max_upload_mb: int = 500
    max_duration_sec: int = 3 * 60 * 60
    allowed_extensions: str = "mp4,mov,m4v,webm,mkv,avi"
    temp_dir: Path = Path("storage/temp")  # relative paths are relative to where uvicorn is started (backend/)
    temp_ttl_hours: int = 24  # old uploads are deleted when the server starts
    ffprobe_bin: str = "ffprobe"  # comes with FFmpeg; uploads are refused if it is missing

    # --- Video links (POST /api/videos/from-url) ------------------------------
    # Comma-separated hosts you AUTHORISE downloads from, e.g. "cdn.example.com,*.mycompany.com".
    # "*.x.com" matches sub-domains only (not x.com itself). EMPTY = the feature is switched off.
    allowed_url_hosts: str = ""
    url_import_allow_http: bool = False  # https only, unless you turn this on
    url_import_max_redirects: int = 3
    url_download_timeout_sec: int = 300  # total time allowed for one download
    url_import_ca_bundle: str | None = None  # path to a CA file, only if your hosts use a private CA
    # DEV / TEST ONLY: allow private & localhost addresses and any port. Never enable in production.
    allow_private_url_hosts: bool = False

    @property
    def allowed_url_host_set(self) -> set[str]:
        return {h.strip().lower().rstrip(".") for h in self.allowed_url_hosts.split(",") if h.strip()}

    @property
    def url_import_enabled(self) -> bool:
        return bool(self.allowed_url_host_set)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def allowed_extension_set(self) -> set[str]:
        return {e.strip().lower().lstrip(".") for e in self.allowed_extensions.split(",") if e.strip()}

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
