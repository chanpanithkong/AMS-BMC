from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "AMS — Accounting Management System"
    APP_ENV: str = "development"
    API_V1_STR: str = "/api/v1"
    BUSINESS_TZ: str = "Asia/Phnom_Penh"
    MOCK_TODAY: str = "2027-04-05"

    DATABASE_URL: str = "postgresql+asyncpg://ams:ams_secret@postgres:5432/ams_db"

    JWT_SECRET_KEY: str = "ams-enterprise-jwt-secret-key-change-in-production-2027"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_SECONDS: int = 900  # 15 minutes (NFR-SEC-007)
    REFRESH_TOKEN_EXPIRE_SECONDS: int = 43200  # 12 hours absolute (NFR-SEC-007)
    IDLE_TIMEOUT_SECONDS: int = 1800  # 30 minutes idle (NFR-SEC-007)
    MAX_FAILED_LOGINS: int = 5
    LOCKOUT_MINUTES: int = 15
    COOKIE_SECURE: bool = False

    CORS_ORIGINS: str = "http://localhost:3000,http://localhost:8080,http://localhost,http://127.0.0.1:3000"

    MINIO_ENDPOINT: str = "minio:9000"
    MINIO_PUBLIC_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin123"
    MINIO_BUCKET: str = "ams-attachments"
    MINIO_REGION: str = "ap-southeast-1"
    MINIO_SECURE: bool = False
    PRESIGNED_EXPIRES_SECONDS: int = 900  # 15-minute AWS SigV4 presigned URL (SEC-005)

    STORAGE_DIR: str = str(Path(__file__).resolve().parents[2] / "storage")
    BACKUP_DIR: str = "/backups"
    AUTO_SEED: bool = True

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
