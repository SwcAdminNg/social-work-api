"""Signing up stores the version of the terms the user ticked to accept."""

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.modules.auth.entity import TermsAcceptance, TermsAcceptanceContextEnum
from app.modules.user.entity import User

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture(autouse=True)
def no_side_effects(monkeypatch):
    """Keep sign-up from sending real email."""
    import app.modules.auth.service as service

    monkeypatch.setattr(service, "email_service", MagicMock())
    monkeypatch.setattr(service, "NotificationService", lambda session: AsyncMock())


def signup_payload(**extra) -> dict:
    name = f"terms_{uuid.uuid4().hex[:8]}"
    return {
        "first_name": "Terms", "last_name": "Test", "username": name, "email": f"{name}@example.com",
        "platform": "NG", "password": "Testing#12345", "confirm_password": "Testing#12345", **extra,
    }


async def acceptances(email: str) -> list[TermsAcceptance]:
    async with AsyncSessionLocal() as session:
        stmt = select(TermsAcceptance).join(User, User.id == TermsAcceptance.user_id).where(User.email == email)
        return list((await session.execute(stmt)).scalars())


async def test_signup_records_the_accepted_version(client):
    payload = signup_payload(accepted_terms_version="2026-12-15")
    response = await client.post("/auth/signup", json=payload)
    assert response.status_code == 201, response.text

    [row] = await acceptances(payload["email"])
    assert row.terms_version == "2026-12-15"
    assert row.context == TermsAcceptanceContextEnum.SIGN_UP
    assert abs(datetime.now(timezone.utc) - row.accepted_at) < timedelta(minutes=1)


async def test_signup_without_a_version_still_works_and_records_nothing(client):
    payload = signup_payload()
    response = await client.post("/auth/signup", json=payload)
    assert response.status_code == 201, response.text
    assert await acceptances(payload["email"]) == []


async def test_signup_rejects_a_malformed_version(client):
    response = await client.post("/auth/signup", json=signup_payload(accepted_terms_version="latest"))
    assert response.status_code == 422
