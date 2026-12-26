from pathlib import Path
import secrets
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    demo_mode: bool = True
    database_url: str = "sqlite+aiosqlite:///./data/router.db"
    admin_password: str = "demo-password"
    session_secret: str = ""
    secure_cookies: bool = False
    google_credentials_file: str = "credentials/service-account.json"
    bitrix_webhook: str = ""
    recrutcrm_url: str = ""
    recrutcrm_api_key: str = ""
    callresult_url: str = ""
    checko_api_key: str = ""
    scheduler_interval_seconds: int = 1800

    def validate_runtime(self):
        if self.scheduler_interval_seconds < 30:
            raise ValueError("Scheduler interval must be at least 30 seconds")
        if not self.demo_mode:
            if len(self.admin_password) < 16 or self.admin_password == "demo-password":
                raise ValueError("Set ADMIN_PASSWORD (16+ characters) for live mode")
            if len(self.session_secret) < 32:
                raise ValueError("Set SESSION_SECRET (32+ characters) for live mode")
        if not self.session_secret:
            self.session_secret = secrets.token_urlsafe(32)
        Path("data").mkdir(exist_ok=True)
        return self
