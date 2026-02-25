import os
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    AUTH_SERVICE_URL: str = "http://auth-service:8000"
    MEDIA_SERVICE_URL: str = "http://media-service:8000"
    SYNC_SERVICE_URL: str = "http://sync-service:8000"
    NOTIFICATION_SERVICE_URL: str = "http://notification-service:8000"
    JWT_SECRET: str = "super_secret_jwt_key_change_in_prod"
    JWT_ALGORITHM: str = "HS256"
    REDIS_URL: str = "redis://redis:6379/0"
    RATE_LIMIT_PER_MINUTE: int = 60

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"


settings = Settings()