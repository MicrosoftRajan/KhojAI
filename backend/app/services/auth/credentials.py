"""Email normalisation and password policy (NIST SP 800-63B style: length, denylist,
no composition rules)."""

from __future__ import annotations

import unicodedata
from functools import lru_cache
from importlib import resources

from email_validator import EmailNotValidError, validate_email

from app.core.exceptions import AppError

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128  # bounds Argon2 input and request cost
EMAIL_MAX_LENGTH = 254


class InvalidEmailError(AppError):
    status_code = 422
    code = "invalid_email"
    message = "The email address is not valid."


class PasswordPolicyError(AppError):
    status_code = 422
    code = "password_policy"
    message = "The password does not meet the password policy."


def normalize_email(raw: str) -> str:
    """Validate syntax (no DNS lookups) and return a canonical, lower-cased form."""
    candidate = unicodedata.normalize("NFKC", raw.strip())
    if not candidate or len(candidate) > EMAIL_MAX_LENGTH:
        raise InvalidEmailError
    try:
        result = validate_email(candidate, check_deliverability=False)
    except EmailNotValidError as exc:
        raise InvalidEmailError from exc
    normalized = result.normalized.lower()
    if len(normalized) > EMAIL_MAX_LENGTH:
        raise InvalidEmailError
    return normalized


@lru_cache(maxsize=1)
def _common_passwords() -> frozenset[str]:
    text = (
        resources.files("app.services.auth")
        .joinpath("common_passwords.txt")
        .read_text(encoding="utf-8")
    )
    return frozenset(
        line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")
    )


def _is_trivial(password: str) -> bool:
    lowered = password.lower()
    if len(set(lowered)) <= 2:  # "aaaaaaaaaaaa", "abababababab"
        return True
    digits = "01234567890123456789"
    letters = "abcdefghijklmnopqrstuvwxyz"
    return lowered in digits or lowered in letters or lowered in digits[::-1]


def check_password_policy(password: str, email_normalized: str) -> None:
    """Raise ``PasswordPolicyError`` (with a safe, specific message) if not acceptable."""
    if len(password) < PASSWORD_MIN_LENGTH:
        raise PasswordPolicyError(f"Password must be at least {PASSWORD_MIN_LENGTH} characters.")
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordPolicyError(f"Password must be at most {PASSWORD_MAX_LENGTH} characters.")
    lowered = password.lower()
    local_part = email_normalized.split("@", 1)[0]
    if len(local_part) >= 4 and local_part in lowered:
        raise PasswordPolicyError("Password must not contain your email address.")
    if lowered in _common_passwords() or _is_trivial(password):
        raise PasswordPolicyError("Password is too common. Choose a less predictable one.")
