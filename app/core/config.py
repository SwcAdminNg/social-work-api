from functools import lru_cache
from urllib.parse import quote

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Social Work Nigeria API"
    app_env: str = "local"
    debug: bool = True

    # Either provide DATABASE_URL (e.g. Railway's ${{Postgres.DATABASE_URL}}) or the
    # discrete POSTGRES_* parts below. DATABASE_URL wins when both are set.
    raw_database_url: str = Field(default="", validation_alias="DATABASE_URL")
    postgres_user: str = ""
    postgres_password: str = ""
    postgres_host: str = ""
    postgres_port: int = 5432
    postgres_db: str = ""

    # JWT / tokens
    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    extended_access_token_expire_minutes: int = 60 * 24 * 30  # 30 days
    refresh_token_expire_days: int = 30
    password_reset_token_expire_minutes: int = 30
    admin_invite_token_expire_minutes: int = 60 * 24 * 7  # 7 days
    instructor_setup_token_expire_minutes: int = 60 * 24 * 7  # 7 days

    # Two-factor authentication (email OTP and authenticator app TOTP)
    two_factor_challenge_expire_minutes: int = 10
    totp_issuer_name: str = "Social Work Nigeria"
    # Optional dedicated key for encrypting stored TOTP secrets. If unset, a key is
    # derived from jwt_secret_key instead so no new required env var is introduced.
    totp_secret_encryption_key: str = ""

    # Frontend
    frontend_url: str = "http://localhost:3000"
    # Separate instructor-facing frontend (different Vercel deployment from the
    # student/admin frontend above) - used for links that must land an instructor
    # on their own app, e.g. the instructor account setup link.
    instructor_frontend_url: str = "https://social-work-instructor.vercel.app"
    # Admin panel address, when it is deployed separately from frontend_url.
    # Used for admin invite links and to allow passkeys on the admin panel.
    # Falls back to frontend_url when empty.
    admin_frontend_url: str = ""

    # Resend (email)
    resend_api_key: str
    resend_from_email: str = "noreply@send.socialworknigeria.org"
    resend_from_name: str = "Social Work Nigeria"

    # Company / HQ info (used in email footers and PDF receipts)
    company_name: str = "Social Work Nigeria"
    company_address: str = "Flat C3, Okonkwo Estate, Jos, Plateau State, Nigeria"
    company_phone: str = "+234 803 447 1063"
    company_support_email: str = "support@socialworknigeria.org"
    company_info_email: str = "info@socialworknigeria.com"
    # Passkeys (WebAuthn). Comma-separated page origins allowed to register and use
    # passkeys, e.g. "https://www.socialworknigeria.org,https://instructor.example.org".
    # Empty uses frontend_url, instructor_frontend_url and localhost:3000-3002;
    # www and bare-domain variants are accepted automatically.
    webauthn_allowed_origins: str = ""
    webauthn_rp_name: str = "Social Work Consultancy Ltd"
    # Limits for the sign-in page's "does this account have a passkey here?" check.
    passkey_check_limit_per_ip: int = 20
    passkey_check_window_seconds: int = 60

    # Mailbox that receives an email for every contact-form enquiry, with the
    # visitor's address as Reply-To. Empty (the default) sends no email; set it
    # once SWCL confirms who monitors the inbox. Enquiries are always stored
    # and shown in the admin either way.
    contact_notify_email: str = ""
    # Contact form abuse limits, per client IP and per sender email.
    contact_rate_limit_per_ip: int = 5
    contact_rate_limit_per_email: int = 3
    contact_rate_limit_window_seconds: int = 600

    company_logo_url: str = "https://www.socialworknigeria.org/_next/image?url=%2Fimages%2Flogo%2Fswc-dark-logo.png&w=640&q=75"
    # Local logo file (checked first, before falling back to company_logo_url) so
    # PDF receipts can embed a full-resolution copy instead of the resized image
    # served by the website's Next.js image proxy.
    company_logo_path: str = "app/static/logo.png"

    # Cloudflare R2 (course documents)
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = ""
    r2_public_url: str = ""
    presigned_url_expire_seconds: int = 600

    # SCORM / interactive packages (course items of type SCORM). The zip is
    # unpacked into R2 at finalize time and served to the learner's iframe via a
    # signed launch token (see app/modules/course/scorm.py).
    scorm_max_package_bytes: int = 500 * 1024 * 1024
    scorm_max_files: int = 5000
    scorm_launch_token_expire_minutes: int = 12 * 60

    # Bunny.net Stream (course videos)
    bunny_stream_library_id: str = ""
    bunny_stream_api_key: str = ""
    bunny_stream_cdn_hostname: str = ""
    bunny_stream_token_auth_key: str = ""
    bunny_tus_upload_expire_seconds: int = 3600
    bunny_webhook_secret: str = ""

    # Paystack
    paystack_secret_key: str = ""
    paystack_public_key: str = ""

    # daily.co (live session video conferencing)
    daily_api_key: str = ""
    daily_api_base_url: str = "https://api.daily.co/v1"
    daily_webhook_secret: str = ""
    # How long before a live session's scheduled start to send the reminder email.
    live_session_reminder_minutes: int = 60
    # How long a freshly-minted recording playback link stays valid (daily.co max: 7 days).
    daily_recording_link_expire_seconds: int = 21600  # 6 hours

    # Tax (Nigeria VAT, applied on top of every purchase's discounted subtotal)
    tax_rate: float = 0.075

    # Upstash QStash
    qstash_url: str = "https://qstash-eu-central-1.upstash.io"
    qstash_token: str = ""
    qstash_current_signing_key: str = ""
    qstash_next_signing_key: str = ""

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Help & Support
    # Base URL this API is publicly reachable at, used to build the absolute QStash
    # callback URL for delayed escalation checks (see app/modules/support/service.py).
    api_base_url: str = "http://localhost:8000"
    support_escalation_minutes: int = 5

    # Gemini-powered assessment authoring
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.7-flash"
    gemini_api_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_api_base_url: str = "https://api.openai.com/v1"
    deepseek_api_key: str = ""
    deepseek_model: str = "deepseek-flash"
    deepseek_api_base_url: str = "https://api.deepseek.com"
    gemini_timeout_seconds: int = 60
    assessment_ai_max_file_size_bytes: int = 10 * 1024 * 1024
    assessment_ai_max_input_chars: int = 40000
    # Retries of a scored quiz are reworded by DeepSeek so they can't be passed from
    # memory (see app/modules/learning/quiz_paraphrase.py). Empty model = deepseek_model.
    quiz_retry_paraphrase_enabled: bool = True
    quiz_paraphrase_model: str = ""

    # JAD AI, the learner's study assistant on document, SCORM and practice-quiz
    # lessons (see app/modules/jad_ai). Answers come from DeepSeek; repeat and
    # near-repeat questions are served from a semantic cache instead.
    jad_ai_enabled: bool = True
    jad_ai_model: str = ""  # empty = deepseek_model
    jad_ai_max_message_chars: int = 1200
    jad_ai_max_answer_tokens: int = 900
    jad_ai_hourly_limit: int = 40
    jad_ai_daily_limit: int = 150
    jad_ai_cache_days: int = 30

    # Learning content governance (see app/modules/governance). Off by default:
    # publishing then behaves exactly as before (owner/admin toggles is_published,
    # admins act as superusers) while versions and audit rows still accrue. Turn
    # on per environment once reviewer roles have been granted.
    content_governance_enabled: bool = False
    # Days a reviewer has to act on a stage before it shows as overdue.
    review_sla_days: int = 5

    @field_validator("gemini_api_key", "openai_api_key", "deepseek_api_key")
    @classmethod
    def _clean_ai_key(cls, value: str) -> str:
        """Drop stray spaces or quotes, and read a blank or .env.example placeholder as "no key"."""
        value = value.strip().strip("\"'").strip()
        return "" if value.lower().startswith("your-") else value

    @model_validator(mode="after")
    def _require_database_config(self) -> "Settings":
        if not self.raw_database_url and not (self.postgres_user and self.postgres_host and self.postgres_db):
            raise ValueError("Set DATABASE_URL, or POSTGRES_USER, POSTGRES_HOST and POSTGRES_DB (plus POSTGRES_PASSWORD)")
        return self

    def _url_with_driver(self, driver: str) -> str:
        if self.raw_database_url:
            # Providers hand out postgres:// or postgresql://; swap in the driver we need.
            rest = self.raw_database_url.split("://", 1)[1]
            return f"postgresql+{driver}://{rest}"
        return (
            f"postgresql+{driver}://{quote(self.postgres_user, safe='')}:{quote(self.postgres_password, safe='')}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def database_url(self) -> str:
        return self._url_with_driver("asyncpg")

    @property
    def sync_database_url(self) -> str:
        """Used by Alembic, which runs migrations synchronously."""
        return self._url_with_driver("psycopg2")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
