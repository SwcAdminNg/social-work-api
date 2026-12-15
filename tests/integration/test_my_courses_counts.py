"""The My Courses tab counts must match the lists, with deleted courses in neither."""

import pytest

from app.core.config import settings
from app.modules.user.entity import UserTypeEnum
from tests.integration.test_coming_soon import _add_lesson, _course, ok

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_deleted_courses_leave_every_tab(client, make_user, monkeypatch):
    monkeypatch.setattr(settings, "content_governance_enabled", False)
    _, teacher = await make_user("Tabteach", UserTypeEnum.INSTRUCTOR)
    _, learner = await make_user("Tablearn")

    async def tabs():
        stats = ok(await client.get("/users/me/dashboard/stats", headers=learner))
        lists = {}
        for key, params in {
            "total_courses_enrolled": {}, "not_started_courses": {"status": "NOT_STARTED"},
            "in_process_courses": {"status": "IN_PROGRESS"}, "completed_courses": {"status": "COMPLETED"},
        }.items():
            r = await client.get("/courses/enrolled", params=params, headers=learner)
            lists[key] = r.json()["meta"]["total_items"]
        lists["bookmarked_courses"] = (await client.get("/courses/bookmarked", headers=learner)).json()["meta"]["total_items"]
        assert {key: stats[key] for key in lists} == lists
        return tuple(lists.values()), stats["completion_rate"]

    ids = {}
    for name, lessons in {"fresh": 1, "half": 2, "done": 1, "gone-fresh": 1, "gone-half": 2, "gone-done": 1}.items():
        cid = (await _course(client, teacher, f"Tab {name}", is_free=True))["id"]
        items = [(await _add_lesson(client, teacher, cid))["id"] for _ in range(lessons)]
        ok(await client.patch(f"/courses/{cid}/publish", params={"is_published": True}, headers=teacher))
        ok(await client.post(f"/learning/courses/{cid}/enroll", headers=learner))
        ok(await client.post(f"/courses/{cid}/bookmark", headers=learner))
        if "fresh" not in name:
            ok(await client.post(f"/learning/courses/{cid}/items/{items[0]}/complete", headers=learner))
        ids[name] = cid

    assert await tabs() == ((6, 2, 2, 2, 6), 50.0)
    for name in ("gone-fresh", "gone-half", "gone-done"):
        ok(await client.delete(f"/courses/{ids[name]}", headers=teacher))
    assert await tabs() == ((3, 1, 1, 1, 3), 50.0)

    # Every course appears exactly once when paging through the list.
    pages = [ok(await client.get("/courses/enrolled", params={"page": p, "page_size": 1}, headers=learner)) for p in (1, 2, 3)]
    assert {c["id"] for page in pages for c in page} == {ids["fresh"], ids["half"], ids["done"]}

    # A saved course that was taken off the site can't be opened, so it isn't listed.
    extra = (await _course(client, teacher, "Tab saved only", is_free=True))["id"]
    await _add_lesson(client, teacher, extra)
    ok(await client.patch(f"/courses/{extra}/publish", params={"is_published": True}, headers=teacher))
    ok(await client.post(f"/courses/{extra}/bookmark", headers=learner))
    assert (await tabs())[0][4] == 4
    ok(await client.patch(f"/courses/{extra}/publish", params={"is_published": False}, headers=teacher))
    assert (await tabs())[0][4] == 3


async def test_a_rejected_openai_key_is_not_tried_on_every_question(monkeypatch):
    import httpx

    from app.modules.jad_ai import embeddings

    calls = []

    async def post(self, url, **kwargs):
        calls.append(url)
        return httpx.Response(401, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(settings, "openai_api_key", "bad-key")
    monkeypatch.setattr(embeddings, "_rejected_until", 0.0)
    for _ in range(3):
        assert (await embeddings.embed("What is safeguarding?"))[0] == embeddings.LOCAL_KIND
    assert len(calls) == 1


async def test_a_deleted_course_leaves_the_cart(client, make_user, monkeypatch):
    monkeypatch.setattr(settings, "content_governance_enabled", False)
    _, teacher = await make_user("Cartteach", UserTypeEnum.INSTRUCTOR)
    _, learner = await make_user("Cartlearn")
    cid = (await _course(client, teacher, "Cart course", is_free=False, price=1000))["id"]
    await _add_lesson(client, teacher, cid)
    ok(await client.patch(f"/courses/{cid}/publish", params={"is_published": True}, headers=teacher))
    assert ok(await client.post("/cart/items", json={"course_id": cid}, headers=learner))["item_count"] == 1
    ok(await client.delete(f"/courses/{cid}", headers=teacher))
    assert ok(await client.get("/cart", headers=learner))["item_count"] == 0
    assert ok(await client.get("/users/me/dashboard/counts", headers=learner))["cart_item_count"] == 0
