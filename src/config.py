from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    binance_api_key: str = ""
    binance_api_secret: str = ""
    binance_testnet: bool = True

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    dashboard_host: str = "0.0.0.0"
    dashboard_port: int = 8080

    check_interval_seconds: int = 300
    base_currency: str = "USDT"
    db_path: str = "bot.db"

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
