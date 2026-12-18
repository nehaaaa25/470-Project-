"""App settings, read from the .env file in the project root."""
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

BASE_DIR = Path(__file__).resolve().parent.parent  # .../ecowaste
UPLOAD_DIR = BASE_DIR / "uploads"  # user-uploaded files (photos); not committed, not public


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8-sig", extra="ignore")

    app_name: str = "EcoWaste"
    secret_key: str = "change-me"  # signs the login cookie; set a long random value in .env

    db_host: str = "localhost"
    db_port: int = 3306
    db_name: str = "ecowaste_db"
    db_user: str = "ecowaste_app"
    db_password: str = ""

    # AI waste scanner (Google Gemini, free tier). Get a key at https://aistudio.google.com/apikey
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    # Online payments (#1 pickup plans, #2 marketplace). Only the gateways' SANDBOX (test) systems are used.
    # Leave these empty to use EcoWaste's built-in test gateway instead (no account needed, no real money).
    sslcommerz_store_id: str = ""  # free sandbox store: https://developer.sslcommerz.com/registration/
    sslcommerz_store_password: str = ""
    bkash_username: str = ""  # bKash tokenized checkout sandbox credentials from bKash
    bkash_password: str = ""
    bkash_app_key: str = ""
    bkash_app_secret: str = ""
    # Address the payment gateway sends the browser back to. Empty = the address used in the browser.
    public_base_url: str = ""

    # #1 one-off pickups are paid individually (taka).
    extra_pickup_fee: Decimal = Decimal("150.00")
    special_pickup_fee: Decimal = Decimal("400.00")

    # Optional full override, e.g. "sqlite:///test.db" for quick tests.
    database_url: str | None = None

    @property
    def sqlalchemy_url(self) -> URL | str:
        if self.database_url:
            return self.database_url
        # URL.create escapes special characters in the password for us.
        return URL.create(
            "mysql+pymysql",
            username=self.db_user,
            password=self.db_password,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
            query={"charset": "utf8mb4"},
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
