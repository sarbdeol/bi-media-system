from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql://biprops:biprops_secret@postgres/media_db"
    REDIS_URL: str = "redis://redis:6379/0"
    AUTH_SERVICE_URL: str = "http://auth-service:8000"
    MINIO_ENDPOINT: str = "minio:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin123"
    MINIO_BUCKET: str = "bi-media"
    MINIO_SECURE: bool = False
    MAX_UPLOAD_SIZE_MB: int = 500

    class Config:
        env_file = ".env"


settings = Settings()