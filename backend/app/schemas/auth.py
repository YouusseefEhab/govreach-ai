from datetime import datetime
from unicodedata import category
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationInfo, field_validator

from app.core.security import normalize_email, validate_mailbox


_COMMON_PASSWORDS = {"password12345678", "123456789012345", "qwertyuiop12345", "correcthorsebatterystaple", "letmeinletmeinletmein"}


def validate_password_strength(password: str, normalized_email: str | None) -> None:
    obvious = password.strip().casefold()
    if (not obvious or len(set(password)) == 1 or obvious in _COMMON_PASSWORDS or obvious == normalized_email
            or any(category(char) in {"Cc", "Cs"} for char in password)):
        raise ValueError("Choose a stronger password")


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    email: str = Field(min_length=1, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=1024)


class AccountEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    email: str = Field(min_length=1, max_length=254)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return normalize_email(validate_mailbox(value.strip(" ")))


class AccountActionConfirmation(AccountEmailRequest):
    token: SecretStr = Field(min_length=43, max_length=43)
    password: SecretStr = Field(min_length=15, max_length=128)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: SecretStr, info: ValidationInfo) -> SecretStr:
        validate_password_strength(value.get_secret_value(), info.data.get("email"))
        return value


class AccountRequestAccepted(BaseModel):
    detail: str = "If eligible, the address will receive account instructions."


class AuthCapabilities(BaseModel):
    registration_enabled: bool


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    email_verified_at: datetime | None


class SessionRead(BaseModel):
    user: UserRead
    csrf_token: str
    idle_expires_at: datetime
    absolute_expires_at: datetime
    server_time: datetime
