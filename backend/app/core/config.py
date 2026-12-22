
from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import re
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

from app.core.mail_crypto import MailUnavailable, load_mail_keys
from app.core.recovery_guard import PILOT_SCHEMA_REVISION
from app.core.security import normalize_email, validate_mailbox
from app.creative_local_image import LocalImageUnavailable, require_demo_settings


PROJECT_ROOT = Path(__file__).resolve().parents[3]
PILOT_DATABASE = "marketpilot_pilot"
PILOT_ROLES = {"api": "marketpilot_runtime", "migrate": "marketpilot_migrator", "mail": "marketpilot_mail"}
_PRIVATE_V4 = tuple(IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


class AuthRateLimit(BaseModel):
    window_seconds: int = Field(default=900, gt=0, le=86400)
    per_ip: int = Field(gt=0, le=100000)
    per_account: int = Field(gt=0, le=100000)


class AuthSMTP(BaseModel):
    model_config = SettingsConfigDict(extra="forbid", hide_input_in_errors=True)

    host: str = Field(min_length=1)
    sender: str = Field(min_length=1, max_length=254)
    port: int = Field(default=465, gt=0, le=65535)
    username: str = Field(min_length=1)
    password: SecretStr = Field(min_length=1)

    @field_validator("sender")
    @classmethod
    def validate_sender(cls, value: str) -> str:
        return validate_mailbox(value)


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


class CreativeLimits(BaseModel):
    model_config = SettingsConfigDict(extra="forbid", hide_input_in_errors=True)

    user_daily: int = Field(default=10, ge=1, le=500, strict=True)
    business_daily: int = Field(default=30, ge=1, le=500, strict=True)
    global_daily: int = Field(default=80, ge=1, le=500, strict=True)
    user_active: int = Field(default=1, ge=1, le=10, strict=True)
    business_active: int = Field(default=2, ge=1, le=10, strict=True)
    global_active: int = Field(default=4, ge=1, le=10, strict=True)


class Settings(BaseSettings):
    app_name: str = "MarketPilot AI"
    app_env: Literal["development", "pilot"] = "development"
    app_debug: bool = True

    database_url: str = Field(default="", repr=False, exclude=True)
    pilot_canonical_host: str | None = None
    pilot_trusted_proxy_ip: IPv4Address | None = None
    pilot_process: Literal["api", "migrate", "mail"] | None = None
    pilot_database_password_file: Path | None = None
    auth_trusted_origin: str | None = None
    auth_idle_timeout_seconds: int = Field(default=1800, gt=0)
    auth_absolute_timeout_seconds: int = Field(default=43200, gt=0)
    auth_registration_enabled: bool = False
    auth_pilot_emails: list[str] = Field(default_factory=list)
    auth_smtp: AuthSMTP | None = None
    auth_mail_keyring_file: Path | None = None
    auth_mail_transport: Literal["fake", "smtp"] | None = None
    auth_mail_smtp_file: Path | None = None
    auth_verification_ttl_seconds: int = Field(default=1800, gt=0, le=3600)
    auth_reset_ttl_seconds: int = Field(default=900, gt=0, le=1800)
    auth_login_limit: AuthRateLimit = AuthRateLimit(per_ip=30, per_account=8)
    auth_registration_limit: AuthRateLimit = AuthRateLimit(per_ip=10, per_account=3)
    auth_verification_limit: AuthRateLimit = AuthRateLimit(per_ip=20, per_account=5)
    auth_recovery_limit: AuthRateLimit = AuthRateLimit(per_ip=20, per_account=5)
    generation_limits: GenerationLimits = GenerationLimits()
    creative_demo_enabled: bool = False
    creative_storage_root: Path | None = None
    creative_limits: CreativeLimits = CreativeLimits()
    creative_image_backend: Literal["pillow", "local_fake"] = "pillow"
    creative_local_image_profile: str | None = None
    creative_local_image_business_id: UUID | None = None
    creative_video_enabled: bool = False
    creative_video_limits: CreativeLimits = CreativeLimits(user_daily=30, business_daily=60, global_daily=120,
                                                          user_active=1, business_active=1, global_active=2)
    marketing_text_provider: Literal["ollama", "disabled", "gemini"] = "ollama"
    ollama_timeout_seconds: float = Field(default=90, gt=0, le=120)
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


    @model_validator(mode="after")
    def validate_profile(self):
        if self.creative_image_backend == "local_fake":
            try:
                require_demo_settings(self)
            except LocalImageUnavailable as error:
                raise ValueError(str(error)) from None
        if self.creative_video_enabled and (
            self.app_env != "development" or not self.creative_demo_enabled or self.auth_registration_enabled
        ):
            raise ValueError("Synthetic video requires the closed development creative demo")
        if self.auth_smtp is not None:
            raise ValueError("Use the dedicated mail worker and its external SMTP file")
        if self.app_env != "pilot" or self.pilot_process != "mail":
            if self.auth_mail_transport == "smtp" or self.auth_mail_smtp_file is not None:
                raise ValueError("SMTP configuration is restricted to the pilot mail worker")
        if self.app_env == "development":
            if not self.database_url:
                raise ValueError("Development requires DATABASE_URL")
            return self

        host = self.pilot_canonical_host
        if (host is None or len(host) > 253 or not re.fullmatch(rf"(?:{_DNS_LABEL}\.)+[a-z][a-z0-9-]*[a-z0-9]", host)
                or host.startswith("localhost.") or host.endswith(".localhost") or len(host.rsplit(".", 1)[-1]) > 63
                or self.auth_trusted_origin != f"https://{host}"):
            raise ValueError("Pilot requires a canonical DNS hostname and its exact HTTPS origin")
        proxy = self.pilot_trusted_proxy_ip
        if proxy is None or not any(proxy in network for network in _PRIVATE_V4):
            raise ValueError("Pilot requires one exact private IPv4 proxy address")
        if self.app_debug or self.auth_registration_enabled or self.auth_pilot_emails:
            raise ValueError("Pilot requires debug and registration to be disabled")
        if self.gemini_api_key.get_secret_value() or self.gemini_cost_bound is not None:
            raise ValueError("Pilot forbids Gemini credentials and billing configuration")
        if self.database_url or self.pilot_process is None or self.pilot_database_password_file is None:
            raise ValueError("Pilot requires a dedicated process role and PostgreSQL password file instead of DATABASE_URL")
        if self.pilot_process in ("api", "mail"):
            try:
                load_mail_keys(self.auth_mail_keyring_file, pilot=True)
            except MailUnavailable:
                raise ValueError("Pilot requires a valid external account-mail keyring") from None
        if self.pilot_process == "mail" and (
            self.auth_mail_transport is None
            or (self.auth_mail_transport == "smtp") != (self.auth_mail_smtp_file is not None)
        ):
            raise ValueError("Pilot mail requires a transport and an external SMTP file only for SMTP mode")
        password = _pilot_database_password(self.pilot_database_password_file)
        self.database_url = URL.create(
            "postgresql+psycopg", PILOT_ROLES[self.pilot_process], password, "db", 5432, PILOT_DATABASE,
        ).render_as_string(hide_password=False)
        return self


def _pilot_database_password(path: Path) -> str:
    try:
        with path.open("r", encoding="ascii") as file:
            password = file.read(130).removesuffix("\n")
    except (OSError, UnicodeError):
        raise ValueError("Pilot PostgreSQL password file is unavailable or invalid") from None
    if (not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", password)
            or any(marker in password.lower() for marker in ("govreach", "placeholder", "change-me", "replace-"))):
        raise ValueError("Pilot PostgreSQL password file requires an operator-provided URL-safe secret")
    return password


def load_settings() -> Settings:
    if os.environ.get("APP_ENV") == "pilot":
        return Settings(app_env="pilot", _env_file=None)
    config = Settings()
    if config.app_env == "pilot":
        raise ValueError("Pilot mode requires explicit process environment opt-in")
    return config


settings = load_settings()
