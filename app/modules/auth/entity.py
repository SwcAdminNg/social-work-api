import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.base_entity import BaseEntity


class TwoFactorPurposeEnum(str, enum.Enum):
    LOGIN = "LOGIN"
    SETUP = "SETUP"


class TermsAcceptanceContextEnum(str, enum.Enum):
    SIGN_UP = "SIGN_UP"


class TermsAcceptance(BaseEntity):
    """Proof that a user agreed to a version of the Terms and Conditions. One row per
    acceptance: add a new row for a new version, never edit or delete an old one."""

    __tablename__ = "terms_acceptances"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True
    )
    # The published document's last-updated date, e.g. "2026-12-15".
    terms_version: Mapped[str] = mapped_column(String(20), nullable=False)
    context: Mapped[TermsAcceptanceContextEnum] = mapped_column(
        Enum(TermsAcceptanceContextEnum, name="terms_acceptance_context_enum", native_enum=True), nullable=False
    )
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RefreshToken(BaseEntity):
    __tablename__ = "refresh_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PasswordResetToken(BaseEntity):
    __tablename__ = "password_reset_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AdminInviteToken(BaseEntity):
    __tablename__ = "admin_invite_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class InstructorSetupToken(BaseEntity):
    __tablename__ = "instructor_setup_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EmailOtpToken(BaseEntity):
    """A one-time 6-digit code emailed to the user, either to complete an email-based
    2FA login challenge or to confirm email as the chosen 2FA method during setup."""

    __tablename__ = "email_otp_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # sha256(f"{user_id}:{code}") — never store the raw code.
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    purpose: Mapped[TwoFactorPurposeEnum] = mapped_column(
        Enum(TwoFactorPurposeEnum, name="two_factor_purpose_enum", native_enum=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
