import os

from pydantic_settings import BaseSettings, SettingsConfigDict

# BROCCO_ENV=local is set by scripts/dev.py. Then no .env file is read at all, so the
# live Supabase database cannot be reached by accident.
LOCAL_MODE = os.getenv("BROCCO_ENV") == "local"


class Settings(BaseSettings):
    DATABASE_URL: str
    DATABASE_URL_ADMIN: str

    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = ""

    GITHUB_CLIENT_ID: str = ""
    GITHUB_CLIENT_SECRET: str = ""
    GITHUB_REDIRECT_URI: str = ""
    
    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 60

    ADMIN_EMAIL: str = "admin@example.com"
    FRONTEND_URL: str = "http://localhost:4200"
    BACKEND_URL: str = "http://localhost:8000"
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""

    model_config = SettingsConfigDict(
        env_file=None if LOCAL_MODE else [".env", "src/.env"],
        extra="ignore"
    )

    @property
    def is_production(self) -> bool:
        return self.BACKEND_URL.startswith("https://")

settings = Settings()
