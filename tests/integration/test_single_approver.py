"""Granting several roles at once, and the admin switch that lets one person
approve everything: off = separate people, on = one person, off again = strict."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

from app.core.config import settings
from app.modules.user.entity import UserTypeEnum

pytestmark = pytest.mark.asyncio(loop_scope="session")

APPROVER_ROLES = ["ACADEMIC_REVIEWER", "ASSESSMENT_MODERATOR", "QA_REVIEWER", "COURSE_LEAD", "HEAD_OF_LEARNING"]


def ok(response, status: int | None = None):
    assert response.status_code < 300 if status is None else response.status_code == status, (
        response.status_code, response.text,
    )
    return response.json().get("data")


def fail(response, status: int, contains: str | None = None):
    assert response.status_code == status, (response.status_code, response.text)
    if contains:
        assert contains.lower() in response.text.lower(), response.text


@pytest.fixture(autouse=True)
def governance_on(monkeypatch):
    monkeypatch.setattr(settings, "content_governance_enabled", True)


@pytest_asyncio.fixture(loop_scope="session")
async def admin(client, make_user):
    """An admin, with the switch put back to its default afterwards."""
    user, headers = await make_user("Root", UserTypeEnum.ADMIN)
    yield user, headers
    await switch(client, headers, False)


async def switch(client, headers, on: bool):
    return ok(await client.patch("/governance/settings", json={"allow_single_approver": on}, headers=headers))


async def make_course(client, headers, title):
    course = ok(await client.post("/courses", json={
        "title": title, "description": "Practice", "level": "BEGINNER", "category": "TEACHING_ACADEMICS",
        "what_you_will_learn": ["Manage cases"],
    }, headers=headers), 201)
    section = ok(await client.post(f"/courses/{course['id']}/sections", json={"title": "Module 1"}, headers=headers), 201)
    quiz = ok(await client.post(f"/courses/{course['id']}/sections/{section['id']}/items", json={
        "title": "Check", "item_type": "ASSESSMENT", "assessment_type": "QUIZ",
    }, headers=headers), 201)
    ok(await client.post(f"/courses/items/{quiz['id']}/quiz/questions", json={
        "text": "Who owns the case?", "options": [
            {"text": "The worker", "is_correct": True}, {"text": "Nobody", "is_correct": False, "order_index": 1},
        ],
    }, headers=headers), 201)
    return course["id"], section["id"]


async def submit(client, headers, cid):
    rid = ok(await client.get(f"/courses/{cid}/governance", headers=headers))["open_revision"]["id"]
    ok(await client.post(f"/governance/revisions/{rid}/submit", json={
        "change_summary": "First version", "declared_risk": "HIGH",
    }, headers=headers))
    return rid


async def test_bulk_grant_is_one_request_and_skips_held_roles(client, make_user, admin):
    _, admin_h = admin
    staff, staff_h = await make_user("Bulky")
    author, author_h = await make_user("Author", UserTypeEnum.INSTRUCTOR)
    a, _ = await make_course(client, author_h, "Bulk A")
    b, _ = await make_course(client, author_h, "Bulk B")

    first = ok(await client.post("/admin/staff-roles/bulk", json={
        "user_id": str(staff.id), "roles": ["QA_REVIEWER", "COURSE_LEAD", "QA_REVIEWER"], "reason": "Joined",
    }, headers=admin_h), 201)
    assert sorted(g["role"] for g in first["granted"]) == ["COURSE_LEAD", "QA_REVIEWER"]
    assert first["already_held"] == []

    again = ok(await client.post("/admin/staff-roles/bulk", json={
        "user_id": str(staff.id), "roles": ["QA_REVIEWER", "LEAD_ASSESSOR"],
    }, headers=admin_h), 201)
    assert [g["role"] for g in again["granted"]] == ["LEAD_ASSESSOR"]
    assert [g["role"] for g in again["already_held"]] == ["QA_REVIEWER"]
    fail(await client.post("/admin/staff-roles/bulk", json={
        "user_id": str(staff.id), "roles": ["QA_REVIEWER", "LEAD_ASSESSOR"],
    }, headers=admin_h), 409, "already")

    # Two roles on each of two courses.
    courses = ok(await client.post("/admin/staff-roles/bulk", json={
        "user_id": str(staff.id), "roles": ["ACADEMIC_REVIEWER", "QA_REVIEWER"], "course_ids": [a, b],
    }, headers=admin_h), 201)
    assert len(courses["granted"]) == 4

    # One unknown course: nothing at all is granted.
    fail(await client.post("/admin/staff-roles/bulk", json={
        "user_id": str(staff.id), "roles": ["INSTRUCTOR"], "course_ids": [a, str(staff.id)],
    }, headers=admin_h), 404)
    member = ok(await client.get("/admin/staff-roles/members?search=bulky", headers=admin_h))[0]
    assert member["active_role_count"] == 7
    entry = ok(await client.get("/governance/audit?entity_type=STAFF_ROLE", headers=admin_h))[0]
    assert entry["subject"]["id"] == str(staff.id) and entry["actor"]["name"].startswith("Root")

    for body in ({"roles": []}, {"roles": ["BOSS"]}):
        fail(await client.post("/admin/staff-roles/bulk", json={"user_id": str(staff.id), **body}, headers=admin_h), 422)
    fail(await client.post("/admin/staff-roles/bulk", json={
        "user_id": str(staff.id), "roles": ["HEAD_OF_LEARNING"],
    }, headers=staff_h), 403)

    # One notification per request, naming every role.
    titles = [n["title"] for n in ok(await client.get("/notifications", headers=staff_h))]
    assert "You were given the QA Reviewer and Course Lead roles" in titles

    ids = [g["id"] for g in courses["granted"]]
    assert len(ok(await client.post("/admin/staff-roles/bulk-revoke", json={"assignment_ids": ids}, headers=admin_h))) == 4
    fail(await client.post("/admin/staff-roles/bulk-revoke", json={"assignment_ids": ids}, headers=admin_h), 409)


async def test_an_expired_role_can_be_granted_again(client, make_user, admin):
    from sqlalchemy import update

    from app.core.database import AsyncSessionLocal
    from app.modules.governance.entity import StaffRoleAssignment

    _, admin_h = admin
    staff, _ = await make_user("Lapsed")
    body = {"user_id": str(staff.id), "role": "QA_REVIEWER"}
    granted = ok(await client.post("/admin/staff-roles", json=body, headers=admin_h), 201)
    async with AsyncSessionLocal() as session:
        await session.execute(
            update(StaffRoleAssignment)
            .where(StaffRoleAssignment.id == granted["id"])
            .values(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
        )
        await session.commit()
    renewed = ok(await client.post("/admin/staff-roles", json=body, headers=admin_h), 201)
    assert renewed["id"] != granted["id"]


async def test_switch_is_off_by_default_admin_only_and_audited(client, make_user, admin):
    _, admin_h = admin
    _, instructor_h = await make_user("Nosy", UserTypeEnum.INSTRUCTOR)
    current = ok(await client.get("/governance/settings", headers=admin_h))
    assert current["allow_single_approver"] is False and current["governance_enabled"] is True
    fail(await client.get("/governance/settings", headers=instructor_h), 403)
    fail(await client.patch("/governance/settings", json={"allow_single_approver": True}, headers=instructor_h), 403)

    solo, _ = await make_user("Solo")
    ok(await client.post("/admin/staff-roles/bulk", json={"user_id": str(solo.id), "roles": APPROVER_ROLES}, headers=admin_h), 201)
    turned_on = await switch(client, admin_h, True)
    assert turned_on["allow_single_approver"] is True and turned_on["updated_by"]["name"].startswith("Root")
    assert str(solo.id) in [p["id"] for p in turned_on["full_approvers"]]
    await switch(client, admin_h, True)  # no change: no second audit row
    rows = ok(await client.get("/governance/audit?entity_type=GOVERNANCE_SETTINGS", headers=admin_h))
    assert [r["action"] for r in rows][:1] == ["SINGLE_APPROVER_ENABLED"]
    assert sum(r["action"] == "SINGLE_APPROVER_ENABLED" for r in rows) == 1


async def test_one_person_takes_a_course_from_draft_to_published(client, make_user, admin):
    _, admin_h = admin
    boss, boss_h = await make_user("Boss", UserTypeEnum.ADMIN)
    cid, _ = await make_course(client, boss_h, "Solo Course")
    ok(await client.post("/admin/staff-roles/bulk", json={"user_id": str(boss.id), "roles": APPROVER_ROLES}, headers=admin_h), 201)
    rid = await submit(client, boss_h, cid)

    async def detail():
        return ok(await client.get(f"/governance/revisions/{rid}", headers=boss_h))

    async def approve():
        return await client.post(f"/governance/revisions/{rid}/decision", json={"decision": "APPROVED"}, headers=boss_h)

    # Off: their own work, so nothing to approve, claim or force.
    d = await detail()
    assert "APPROVE" not in d["available_actions"] and "FORCE_APPROVE" not in d["available_actions"]
    assert "contributed" in d["blocked_reason"] and d["single_approver_allowed"] is False
    fail(await approve(), 403, "contributed")
    fail(await client.post(f"/governance/revisions/{rid}/claim", headers=boss_h), 403)

    # On: every stage in turn, then publish.
    await switch(client, admin_h, True)
    d = await detail()
    assert {"APPROVE", "CLAIM", "FORCE_APPROVE"} <= set(d["available_actions"]) and d["single_approver_allowed"] is True
    inbox = ok(await client.get("/governance/approval-centre?view=awaiting_me", headers=boss_h))
    assert rid in [r["id"] for r in inbox]
    ok(await approve())

    # Off half way through: the strict rules are back for the stages that are left.
    await switch(client, admin_h, False)
    fail(await approve(), 403)
    await switch(client, admin_h, True)

    stages = 1
    while (d := await detail())["status"] != "READY_TO_PUBLISH":
        ok(await approve())
        stages += 1
        assert stages < 10
    assert stages == 5
    ok(await client.post(f"/governance/revisions/{rid}/publish", headers=boss_h))

    trail = ok(await client.get(f"/governance/audit?revision_id={rid}&action=DECISION_APPROVED", headers=admin_h))
    assert len(trail) == 5 and all(r["metadata_json"]["single_approver"] == "OWN_WORK" for r in trail)


async def test_switch_never_replaces_the_roles(client, make_user, admin):
    _, admin_h = admin
    author, author_h = await make_user("Writer", UserTypeEnum.INSTRUCTOR)
    cid, _ = await make_course(client, author_h, "No Shortcut")
    rid = await submit(client, author_h, cid)
    await switch(client, admin_h, True)
    for headers in (author_h, admin_h):
        fail(await client.post(
            f"/governance/revisions/{rid}/decision", json={"decision": "APPROVED"}, headers=headers
        ), 403)


async def test_one_person_marks_moderates_and_approves_an_essay(client, make_user, admin):
    _, admin_h = admin
    tutor, tutor_h = await make_user("Tutor", UserTypeEnum.INSTRUCTOR)
    learner, learner_h = await make_user("Learner")
    ok(await client.post("/admin/staff-roles/bulk", json={"user_id": str(tutor.id), "roles": APPROVER_ROLES}, headers=admin_h), 201)
    cid, section_id = await make_course(client, tutor_h, "Essay Course")
    essay = ok(await client.post(f"/courses/{cid}/sections/{section_id}/items", json={
        "title": "Reflective essay", "item_type": "ASSESSMENT", "assessment_type": "ESSAY", "order_index": 1,
        "essay_settings": {"question": "Reflect", "description": "500 words", "submission_mode": "TEXT",
                           "requires_moderation": True},
    }, headers=tutor_h), 201)

    mark_id = await _essay_mark(learner, cid, essay["id"], tutor)
    ok(await client.post(f"/essay-marks/{mark_id}/submit", headers=tutor_h))
    fail(await client.post(f"/essay-marks/{mark_id}/moderate", json={"action": "APPROVE"}, headers=tutor_h), 403)

    await switch(client, admin_h, True)
    moderated = ok(await client.post(f"/essay-marks/{mark_id}/moderate", json={"action": "APPROVE"}, headers=tutor_h))
    assert "APPROVE" in moderated["available_actions"]
    await switch(client, admin_h, False)
    fail(await client.post(f"/essay-marks/{mark_id}/approve", json={}, headers=tutor_h), 403)
    await switch(client, admin_h, True)
    assert ok(await client.post(f"/essay-marks/{mark_id}/approve", json={}, headers=tutor_h))["status"] == "APPROVED"


async def _essay_mark(learner, course_id, item_id, marker):
    """A submitted essay with a draft mark, written directly: enrolment and
    submission are covered by test_content_governance_flow."""
    from app.core.database import AsyncSessionLocal
    from app.modules.learning.entity import EssaySubmission
    from app.modules.marking.entity import EssayMark, LearnerResultStatusEnum

    async with AsyncSessionLocal() as session:
        submission = EssaySubmission(user_id=learner.id, item_id=uuid.UUID(item_id), content_text="My reflection",
                                    submitted_at=datetime.now(timezone.utc))
        session.add(submission)
        await session.flush()
        mark = EssayMark(
            submission_id=submission.id, item_id=uuid.UUID(item_id), course_id=uuid.UUID(course_id),
            learner_id=learner.id, attempt_no=1, status=LearnerResultStatusEnum.DRAFT_MARK, marker_id=marker.id,
            score=60, feedback="Good",
        )
        session.add(mark)
        await session.commit()
        return str(mark.id)
