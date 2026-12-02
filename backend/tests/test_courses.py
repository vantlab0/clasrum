"""Topic-library API: real per-student courses + topics, ownership, ordering."""
from __future__ import annotations


async def test_courses_require_auth(client):
    assert (await client.get("/api/v1/courses")).status_code == 401


async def test_empty_then_create_course(client, seeded_student, auth_headers):
    h = auth_headers(seeded_student)
    r = await client.get("/api/v1/courses", headers=h)
    assert r.status_code == 200
    assert r.json()["items"] == [] and r.json()["total"] == 0
    c = await client.post("/api/v1/courses", json={"title": "Calculus", "subject": "Math"}, headers=h)
    assert c.status_code == 201, c.text
    items = (await client.get("/api/v1/courses", headers=h)).json()["items"]
    assert len(items) == 1 and items[0]["title"] == "Calculus"
    assert items[0]["topic_count"] == 0


async def test_course_search_and_ordering(client, seeded_student, auth_headers):
    h = auth_headers(seeded_student)
    for i, title in enumerate(["Physics", "Calculus", "Calculus Advanced", "Biology"]):
        await client.post("/api/v1/courses", json={"title": title, "order_index": i}, headers=h)
    all_items = (await client.get("/api/v1/courses", headers=h)).json()["items"]
    assert [c["title"] for c in all_items] == ["Physics", "Calculus", "Calculus Advanced", "Biology"]
    filtered = (await client.get("/api/v1/courses?q=calculus", headers=h)).json()["items"]
    assert {c["title"] for c in filtered} == {"Calculus", "Calculus Advanced"}


async def test_topics_ordering_search_and_isolation(client, seeded_student, other_student, auth_headers):
    h = auth_headers(seeded_student)
    course = (await client.post("/api/v1/courses", json={"title": "Calculus"}, headers=h)).json()
    cid = course["id"]
    for i, t in enumerate(["Limits", "Derivatives", "Integrals", "Series"]):
        await client.post(f"/api/v1/courses/{cid}/topics", json={"title": t, "order_index": i}, headers=h)
    topics = (await client.get(f"/api/v1/courses/{cid}/topics", headers=h)).json()
    assert [t["title"] for t in topics["items"]] == ["Limits", "Derivatives", "Integrals", "Series"]
    assert topics["total"] == 4
    # search
    filtered = (await client.get(f"/api/v1/courses/{cid}/topics?q=deriv", headers=h)).json()["items"]
    assert [t["title"] for t in filtered] == ["Derivatives"]
    # pagination
    page = (await client.get(f"/api/v1/courses/{cid}/topics?limit=2&offset=2", headers=h)).json()
    assert [t["title"] for t in page["items"]] == ["Integrals", "Series"]
    # ownership: other student can't read topics
    h2 = auth_headers(other_student)
    assert (await client.get(f"/api/v1/courses/{cid}/topics", headers=h2)).status_code in (403, 404)
    assert (await client.get(f"/api/v1/courses/{cid}", headers=h2)).status_code in (403, 404)


async def test_owned_course_isolation(client, seeded_student, other_student, auth_headers):
    h1 = auth_headers(seeded_student)
    h2 = auth_headers(other_student)
    await client.post("/api/v1/courses", json={"title": "Private"}, headers=h1)
    assert (await client.get("/api/v1/courses", headers=h2)).json()["total"] == 0
