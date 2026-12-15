"""Coming Soon courses: listed publicly, closed to enrolment and purchase; and
replacing a cover image never breaks the one learners currently see."""

import pytest

from app.core.config import settings
from app.core.storage import get_r2_client
from app.modules.user.entity import UserTypeEnum

pytestmark = pytest.mark.asyncio(loop_scope="session")


def ok(response, status: int | None = None):
    assert response.status_code < 300 if status is None else response.status_code == status, (
        response.status_code, response.text,
    )
    return response.json().get("data")


@pytest.fixture(autouse=True)
def governance_off(monkeypatch):
    monkeypatch.setattr(settings, "content_governance_enabled", False)


async def _course(client, headers, title, **extra):
    return ok(await client.post("/courses", json={
        "title": title, "description": "d", "level": "BEGINNER", "category": "TEACHING_ACADEMICS", **extra,
    }, headers=headers), 201)


async def _add_lesson(client, headers, cid):
    section = ok(await client.post(f"/courses/{cid}/sections", json={"title": "S1"}, headers=headers), 201)
    return ok(await client.post(f"/courses/{cid}/sections/{section['id']}/items", json={
        "title": "Reading", "item_type": "LINKS", "url": "https://example.com", "label": "x",
    }, headers=headers), 201)


async def _listed(client, title):
    return [c for c in ok(await client.get("/courses", params={"search": title})) if c["title"] == title]


def _set(client, cid, value, headers):
    return client.patch(f"/courses/{cid}/coming-soon", params={"is_coming_soon": value}, headers=headers)


async def test_unfinished_course_is_announced_but_closed(client, make_user):
    _, teacher = await make_user("Soonteach", UserTypeEnum.INSTRUCTOR)
    _, learner = await make_user("Soonlearn")
    course = await _course(client, teacher, "Soon paid course", is_free=False, price=5000)
    cid, slug = course["id"], course["slug"]

    # A plain draft stays private.
    assert course["is_coming_soon"] is False
    assert await _listed(client, "Soon paid course") == []
    ok(await client.get(f"/courses/{slug}"), 404)

    await _add_lesson(client, teacher, cid)
    assert ok(await _set(client, cid, True, teacher))["is_coming_soon"] is True

    [listed] = await _listed(client, "Soon paid course")
    assert listed["is_coming_soon"] is True and listed["is_published"] is False
    detail = ok(await client.get(f"/courses/{slug}", headers=learner))
    assert detail["is_coming_soon"] is True and detail["sections"] == []

    # Every way in is shut.
    pay = {"transaction_type": "COURSE_PURCHASE", "related_id": cid, "gateway": "PAYSTACK"}
    ok(await client.post(f"/learning/courses/{cid}/enroll", headers=learner), 409)
    ok(await client.post("/cart/items", json={"course_id": cid}, headers=learner), 409)
    ok(await client.post("/payments/initialize", json=pay, headers=learner), 409)

    # Turning it off makes the draft private again, and drafts can't be paid for.
    ok(await _set(client, cid, False, teacher))
    ok(await client.get(f"/courses/{slug}"), 404)
    ok(await client.post("/payments/initialize", json=pay, headers=learner), 404)


async def test_publishing_releases_the_course_and_learners_keep_access(client, make_user):
    _, teacher = await make_user("Soonrelease", UserTypeEnum.INSTRUCTOR)
    _, early = await make_user("Soonearly")
    _, late = await make_user("Soonlate")
    course = await _course(client, teacher, "Soon free course", is_free=True)
    cid, slug = course["id"], course["slug"]
    ok(await _set(client, cid, True, teacher))
    await _add_lesson(client, teacher, cid)

    released = ok(await client.patch(f"/courses/{cid}/publish", params={"is_published": True}, headers=teacher))
    assert released["is_published"] is True and released["is_coming_soon"] is False
    ok(await client.post(f"/learning/courses/{cid}/enroll", headers=early))

    # A live course that turns out to be incomplete can be put back to Coming Soon.
    ok(await _set(client, cid, True, teacher))
    ok(await client.post(f"/learning/courses/{cid}/enroll", headers=late), 409)
    assert ok(await client.get(f"/courses/{slug}", headers=late))["sections"] == []
    mine = ok(await client.get(f"/courses/{slug}", headers=early))
    assert mine["is_enrolled"] is True and len(mine["sections"]) == 1

    # Unpublishing takes it off the site completely.
    off = ok(await client.patch(f"/courses/{cid}/publish", params={"is_published": False}, headers=teacher))
    assert off["is_coming_soon"] is False
    ok(await client.get(f"/courses/{slug}"), 404)


async def test_only_the_owner_or_an_admin_can_change_it(client, make_user):
    _, owner = await make_user("Soonowner", UserTypeEnum.INSTRUCTOR)
    _, other = await make_user("Soonother", UserTypeEnum.INSTRUCTOR)
    _, learner = await make_user("Soonpupil")
    _, admin = await make_user("Soonadmin", UserTypeEnum.ADMIN)
    cid = (await _course(client, owner, "Soon owned course"))["id"]
    ok(await _set(client, cid, True, other), 403)
    ok(await _set(client, cid, True, learner), 403)
    ok(await _set(client, cid, True, admin))


async def test_works_with_governance_on(client, make_user, monkeypatch):
    monkeypatch.setattr(settings, "content_governance_enabled", True)
    _, owner = await make_user("Soongov", UserTypeEnum.INSTRUCTOR)
    course = await _course(client, owner, "Soon governed course")
    ok(await _set(client, course["id"], True, owner))
    assert len(await _listed(client, "Soon governed course")) == 1
    cid = course["id"]
    managed = ok(await client.get(f"/courses/manage/{cid}", headers=owner))
    assert managed["is_coming_soon"] is True

    # Still in review: the label and the cover can change, as neither needs approval.
    await _add_lesson(client, owner, cid)
    rid = ok(await client.get(f"/courses/manage/{cid}", headers=owner))["governance"]["open_revision"]["id"]
    ok(await client.post(f"/governance/revisions/{rid}/submit", json={"change_summary": "First"}, headers=owner))
    new = "https://img.test/new.png"
    ok(await client.patch(f"/courses/{cid}", json={"thumbnail_url": new}, headers=owner))
    ok(await _set(client, cid, False, owner))
    managed = ok(await client.get(f"/courses/manage/{cid}", headers=owner))
    assert managed["is_coming_soon"] is False and managed["thumbnail_url"] == new


async def test_replacing_a_cover_keeps_the_old_image_until_the_new_one_is_saved(client, make_user, monkeypatch):
    r2 = get_r2_client()
    deleted = []
    monkeypatch.setattr(r2, "delete_object", deleted.append)
    monkeypatch.setattr(r2, "generate_upload_url", lambda key, content_type=None: "https://upload.test/x")
    _, owner = await make_user("Sooncover", UserTypeEnum.INSTRUCTOR)
    old = "https://img.test/old.png"
    cid = (await _course(client, owner, "Soon cover course", thumbnail_url=old))["id"]

    async def current():
        return ok(await client.get(f"/courses/manage/{cid}", headers=owner))["thumbnail_url"]

    body = {"file_name": "new.png", "content_type": "image/png"}
    url = f"/courses/manage/{cid}/thumbnail-upload-url"
    target = ok(await client.post(url, json={**body, "activate": False}, headers=owner))
    assert await current() == old
    ok(await client.patch(f"/courses/{cid}", json={"thumbnail_url": target["thumbnail_url"]}, headers=owner))
    assert await current() == target["thumbnail_url"]

    # Pages loaded before this change don't send `activate`.
    target = ok(await client.post(url, json=body, headers=owner))
    assert await current() == target["thumbnail_url"]
    assert deleted == []


async def test_cached_course_page_still_recognises_enrolled_learners(client, make_user, monkeypatch):
    """Cached entries are JSON; ids must be restored or everyone looks unenrolled."""
    import json

    from app.modules.course import service

    store = {}

    async def get(key):
        return json.loads(store[key]) if key in store else None

    async def put(key, value, expire=300):
        store[key] = json.dumps(value)

    monkeypatch.setattr(service, "get_cache", get)
    monkeypatch.setattr(service, "set_cache", put)
    _, teacher = await make_user("Sooncache", UserTypeEnum.INSTRUCTOR)
    _, learner = await make_user("Sooncached")
    course = await _course(
        client, teacher, "Soon cached course", access_mode="SCHEDULED",
        access_start_date="2020-01-01T00:00:00Z", access_end_date="2099-01-01T00:00:00Z",
    )
    await _add_lesson(client, teacher, course["id"])
    ok(await client.patch(f"/courses/{course['id']}/publish", params={"is_published": True}, headers=teacher))
    ok(await client.post(f"/learning/courses/{course['id']}/enroll", headers=learner))
    for _ in range(2):  # first fills the cache, second reads it
        assert ok(await client.get(f"/courses/{course['slug']}", headers=learner))["is_enrolled"] is True
    key = f"course:slug:{course['slug']}"
    entry = json.loads(store[key])
    del entry["is_coming_soon"]  # an entry cached by the previous release
    store[key] = json.dumps(entry)
    assert ok(await client.get(f"/courses/{course['slug']}", headers=learner))["is_coming_soon"] is False
