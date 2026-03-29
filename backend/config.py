from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    GEMINI_API_KEY: str = Field(
        default="",
        validation_alias=AliasChoices("GEMINI_API_KEY", "OPENAI_API_KEY"),
    )
    GEMINI_API_BASE: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta/openai/",
        validation_alias=AliasChoices("GEMINI_API_BASE", "OPENAI_API_BASE"),
    )
    GEMINI_MODEL: str = Field(
        default="gemini-2.5-flash",
        validation_alias=AliasChoices("GEMINI_MODEL", "MODEL_NAME"),
    )
    DATABASE_URL: str = "sqlite:///./forge.db"

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
