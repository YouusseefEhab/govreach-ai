
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.security import normalize_email, validate_mailbox


PROJECT_ROOT = Path(__file__).resolve().parents[3]


class AuthRateLimit(BaseModel):
    window_seconds: int = Field(default=900, gt=0, le=86400)
    per_ip: int = Field(gt=0, le=100000)
    per_account: int = Field(gt=0, le=100000)


class AuthSMTP(BaseModel):
    host: str = Field(min_length=1)
    sender: str = Field(min_length=1, max_length=254)
    port: int = Field(default=465, gt=0, le=65535)
    username: str = Field(min_length=1)
    password: SecretStr = Field(min_length=1)


class GenerationLimits(BaseModel):
    model_config = SettingsConfigDict(extra="forbid", hide_input_in_errors=True)

    user_requests_per_day: int = Field(default=20, gt=0, le=10000, strict=True)
    business_requests_per_day: int = Field(default=60, gt=0, le=10000, strict=True)
    global_requests_per_day: int = Field(default=200, gt=0, le=10000, strict=True)
    user_concurrency: int = Field(default=2, gt=0, le=100, strict=True)
    business_concurrency: int = Field(default=3, gt=0, le=100, strict=True)
    global_concurrency: int = Field(default=6, gt=0, le=100, strict=True)
    spend_ceiling_microusd: int = Field(default=5_000_000, ge=0, le=10**15, strict=True)
    review_after_seconds: int = Field(default=300, ge=120, le=86400, strict=True)


class GeminiCostBound(BaseModel):
    model_config = SettingsConfigDict(extra="forbid", hide_input_in_errors=True)

    model: str = Field(min_length=1, max_length=120)
    max_billable_input_tokens: int = Field(gt=0, le=10**8, strict=True)
    max_billable_output_tokens: int = Field(gt=0, le=10**8, strict=True)
    input_microusd_per_million_tokens: int = Field(gt=0, le=10**12, strict=True)
    output_microusd_per_million_tokens: int = Field(gt=0, le=10**12, strict=True)
    fixed_microusd_per_call: int = Field(ge=0, le=10**12, strict=True)


class Settings(BaseSettings):
    app_name: str = "MarketPilot AI"
    app_env: str = "development"
    app_debug: bool = True

    database_url: str
    redis_url: str

    jwt_secret: str
    auth_trusted_origin: str | None = None
    auth_idle_timeout_seconds: int = Field(default=1800, gt=0)
    auth_absolute_timeout_seconds: int = Field(default=43200, gt=0)
    auth_registration_enabled: bool = False
    auth_pilot_emails: list[str] = Field(default_factory=list)
    auth_smtp: AuthSMTP | None = None
    auth_verification_ttl_seconds: int = Field(default=1800, gt=0, le=3600)
    auth_reset_ttl_seconds: int = Field(default=900, gt=0, le=1800)
    auth_login_limit: AuthRateLimit = AuthRateLimit(per_ip=30, per_account=8)
    auth_registration_limit: AuthRateLimit = AuthRateLimit(per_ip=10, per_account=3)
    auth_verification_limit: AuthRateLimit = AuthRateLimit(per_ip=20, per_account=5)
    auth_recovery_limit: AuthRateLimit = AuthRateLimit(per_ip=20, per_account=5)
    generation_limits: GenerationLimits = GenerationLimits()
    openai_api_key: str = ""
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = Field(default="gemini-3.5-flash-lite", min_length=1)
    gemini_timeout_seconds: float = Field(default=90, gt=0, le=120)
    gemini_cost_bound: GeminiCostBound | None = None

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    @field_validator("auth_pilot_emails")
    @classmethod
    def validate_pilot_emails(cls, addresses: list[str]) -> list[str]:
        identities = set()
        for address in addresses:
            identity = normalize_email(validate_mailbox(address))
            if identity in identities:
                raise ValueError("AUTH_PILOT_EMAILS contains duplicate email identities")
            identities.add(identity)
        return addresses

    @field_validator("auth_trusted_origin")
    @classmethod
    def validate_auth_origin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError:
            raise ValueError("AUTH_TRUSTED_ORIGIN must be an exact HTTPS origin") from None
        if (
            parts.scheme != "https" or not parts.hostname or parts.username is not None
            or value != f"https://{parts.netloc}" or port in (0, 443)
            or not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in value)
            or "\\" in value or "*" in value
        ):
            raise ValueError("AUTH_TRUSTED_ORIGIN must be an exact HTTPS origin")
        return value

    @model_validator(mode="after")
    def validate_auth_timeouts(self):
        if self.auth_idle_timeout_seconds > self.auth_absolute_timeout_seconds:
            raise ValueError("Auth idle timeout must not exceed the absolute timeout")
        return self


settings = Settings()
