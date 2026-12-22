"""Negative authorization matrix: IDOR/BOLA, RBAC, privilege escalation, mass assignment.

Actors: A owns WA; B owns WB (other tenant); E is editor in WA; V is viewer in WA.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from tests.integration.conftest import Api, User

pytestmark = pytest.mark.integration


@dataclass
class World:
    api: Api
    a: User
    b: User
    e: User
    v: User

    @property
    def wa(self) -> str:
        return self.a.workspace_id


async def _add(api: Api, owner: User, ws: str, email: str, role: str) -> None:
    r = await owner.client.post(
        f"/api/v1/workspaces/{ws}/members", json={"email": email, "role": role}, headers=owner.auth
    )
    assert r.status_code == 201, r.text


@pytest.fixture
async def world(api: Api) -> World:
    a, b = await api.user("owner.a@example.com"), await api.user("owner.b@example.com")
    e, v = await api.user("editor.e@example.com"), await api.user("viewer.v@example.com")
    await _add(api, a, a.workspace_id, e.email, "editor")
    await _add(api, a, a.workspace_id, v.email, "viewer")
    return World(api=api, a=a, b=b, e=e, v=v)


def _endpoints(w: World) -> list[tuple[str, str, dict[str, Any] | None]]:
    ws = w.wa
    return [
        ("GET", f"/api/v1/workspaces/{ws}", None),
        ("PATCH", f"/api/v1/workspaces/{ws}", {"name": "renamed"}),
        ("GET", f"/api/v1/workspaces/{ws}/members", None),
        ("POST", f"/api/v1/workspaces/{ws}/members", {"email": w.b.email, "role": "viewer"}),
        ("PATCH", f"/api/v1/workspaces/{ws}/members/{w.v.id}", {"role": "editor"}),
        ("DELETE", f"/api/v1/workspaces/{ws}/members/{w.e.id}", None),
    ]


async def _call(
    user: User | None, w: World, method: str, path: str, body: Any, token: str | None = None
) -> Any:
    client = user.client if user else w.api.client()
    headers = {"Authorization": f"Bearer {token}"} if token else (user.auth if user else {})
    return await client.request(method, path, json=body, headers=headers)


async def test_unauthenticated_and_forged_tokens_get_401(world: World) -> None:
    forged = world.a.token[:-4] + ("AAAA" if not world.a.token.endswith("AAAA") else "BBBB")
    for method, path, body in [*_endpoints(world), ("GET", "/api/v1/workspaces", None)]:
        for token in (None, forged, "not.a.jwt"):
            r = await _call(None, world, method, path, body, token=token)
            assert r.status_code == 401, (method, path, token)
            assert r.headers["www-authenticate"] == "Bearer"


async def test_other_tenant_gets_404_indistinguishable_from_missing(world: World) -> None:
    missing = await world.b.client.get(f"/api/v1/workspaces/{uuid.uuid4()}", headers=world.b.auth)
    assert missing.status_code == 404
    expected = {k: v for k, v in missing.json()["error"].items() if k != "request_id"}
    for method, path, body in _endpoints(world):
        r = await _call(world.b, world, method, path, body)
        assert r.status_code == 404, (method, path)
        got = {k: v for k, v in r.json()["error"].items() if k != "request_id"}
        assert got == expected


@pytest.mark.parametrize("actor", ["e", "v"])
async def test_non_owners_cannot_manage(world: World, actor: str) -> None:
    user: User = getattr(world, actor)
    expected = {"GET": 200, "PATCH": 403, "POST": 403, "DELETE": 403}
    for method, path, body in _endpoints(world):
        if method == "DELETE":  # removing someone else (self-leave is allowed by design)
            path = f"/api/v1/workspaces/{world.wa}/members/{world.a.id}"
        r = await _call(user, world, method, path, body)
        assert r.status_code == expected[method], (actor, method, path, r.text)


async def test_owner_can_manage(world: World) -> None:
    for method, path, body in _endpoints(world):
        r = await _call(world.a, world, method, path, body)
        assert r.status_code in (200, 201, 204), (method, path, r.text)


async def test_viewer_cannot_escalate_self(world: World) -> None:
    r = await world.v.client.patch(
        f"/api/v1/workspaces/{world.wa}/members/{world.v.id}",
        json={"role": "owner"},
        headers=world.v.auth,
    )
    assert r.status_code == 403
    members = await world.a.client.get(
        f"/api/v1/workspaces/{world.wa}/members", headers=world.a.auth
    )
    assert {m["email"]: m["role"] for m in members.json()}[world.v.email] == "viewer"


async def test_owner_cannot_change_own_role(world: World) -> None:
    r = await world.a.client.patch(
        f"/api/v1/workspaces/{world.wa}/members/{world.a.id}",
        json={"role": "viewer"},
        headers=world.a.auth,
    )
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_role_change"


async def test_last_owner_cannot_leave_until_another_owner_exists(world: World) -> None:
    path = f"/api/v1/workspaces/{world.wa}/members/{world.a.id}"
    r = await world.a.client.delete(path, headers=world.a.auth)
    assert r.status_code == 409 and r.json()["error"]["code"] == "last_owner"
    r = await world.a.client.patch(
        f"/api/v1/workspaces/{world.wa}/members/{world.e.id}",
        json={"role": "owner"},
        headers=world.a.auth,
    )
    assert r.status_code == 200
    assert (await world.a.client.delete(path, headers=world.a.auth)).status_code == 204
    # A is gone: now a stranger to WA.
    r = await world.a.client.get(f"/api/v1/workspaces/{world.wa}", headers=world.a.auth)
    assert r.status_code == 404


async def test_non_owner_can_leave_but_not_remove_others(world: World) -> None:
    r = await world.v.client.delete(
        f"/api/v1/workspaces/{world.wa}/members/{world.e.id}", headers=world.v.auth
    )
    assert r.status_code == 403
    r = await world.v.client.delete(
        f"/api/v1/workspaces/{world.wa}/members/{world.v.id}", headers=world.v.auth
    )
    assert r.status_code == 204
    r = await world.v.client.get(f"/api/v1/workspaces/{world.wa}", headers=world.v.auth)
    assert r.status_code == 404


async def test_membership_revocation_is_immediate(world: World) -> None:
    r = await world.a.client.delete(
        f"/api/v1/workspaces/{world.wa}/members/{world.v.id}", headers=world.a.auth
    )
    assert r.status_code == 204
    # V's existing access token is still valid, but the role is read from the DB.
    r = await world.v.client.get(f"/api/v1/workspaces/{world.wa}", headers=world.v.auth)
    assert r.status_code == 404


async def test_concurrent_mutual_demotion_keeps_an_owner(world: World) -> None:
    await world.a.client.patch(
        f"/api/v1/workspaces/{world.wa}/members/{world.e.id}",
        json={"role": "owner"},
        headers=world.a.auth,
    )
    a_demotes_e = world.a.client.patch(
        f"/api/v1/workspaces/{world.wa}/members/{world.e.id}",
        json={"role": "viewer"},
        headers=world.a.auth,
    )
    e_demotes_a = world.e.client.patch(
        f"/api/v1/workspaces/{world.wa}/members/{world.a.id}",
        json={"role": "viewer"},
        headers=world.e.auth,
    )
    results = await asyncio.gather(a_demotes_e, e_demotes_a)
    codes = sorted(r.status_code for r in results)
    assert codes[0] == 200 and codes[1] in (403, 404), codes
    members = await world.v.client.get(
        f"/api/v1/workspaces/{world.wa}/members", headers=world.v.auth
    )
    owners = [m for m in members.json() if m["role"] == "owner"]
    assert len(owners) == 1


async def test_member_add_errors(world: World) -> None:
    base = f"/api/v1/workspaces/{world.wa}/members"
    r = await world.a.client.post(
        base, json={"email": "nobody@example.com", "role": "viewer"}, headers=world.a.auth
    )
    assert r.status_code == 404 and r.json()["error"]["code"] == "user_not_found"
    r = await world.a.client.post(
        base, json={"email": world.v.email, "role": "viewer"}, headers=world.a.auth
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_member"
    r = await world.a.client.post(
        base, json={"email": world.b.email, "role": "superadmin"}, headers=world.a.auth
    )
    assert r.status_code == 422


async def test_member_add_rate_limited(api_factory: Any) -> None:
    api = await api_factory(member_add_max_per_hour=2)
    a = await api.user("rl.owner@example.com")
    base = f"/api/v1/workspaces/{a.workspace_id}/members"
    for _ in range(2):
        await a.client.post(
            base, json={"email": "nobody@example.com", "role": "viewer"}, headers=a.auth
        )
    r = await a.client.post(
        base, json={"email": "nobody@example.com", "role": "viewer"}, headers=a.auth
    )
    assert r.status_code == 429


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("POST", "", {"name": "x", "created_by": "00000000-0000-0000-0000-000000000000"}),
        ("POST", "", {"name": "x", "id": "00000000-0000-0000-0000-000000000000"}),
        ("PATCH", "/{ws}", {"name": "x", "deleted_at": None}),
        ("POST", "/{ws}/members", {"email": "x@example.com", "role": "viewer", "added_by": "x"}),
        ("PATCH", "/{ws}/members/{uid}", {"role": "editor", "user_id": "x"}),
        ("POST", "", {"name": ""}),
        ("POST", "", {"name": "bad\x00name"}),
        ("POST", "", {"name": "x" * 101}),
    ],
)
async def test_mass_assignment_and_invalid_bodies_rejected(
    world: World, method: str, suffix: str, body: dict[str, Any]
) -> None:
    path = "/api/v1/workspaces" + suffix.format(ws=world.wa, uid=world.v.id)
    r = await world.a.client.request(method, path, json=body, headers=world.a.auth)
    assert r.status_code == 422, r.text


async def test_list_shows_only_own_workspaces_and_paginates(world: World) -> None:
    for i in range(3):
        r = await world.b.client.post(
            "/api/v1/workspaces", json={"name": f"B{i}"}, headers=world.b.auth
        )
        assert r.status_code == 201
    seen: list[str] = []
    cursor = None
    while True:
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        r = await world.b.client.get("/api/v1/workspaces", params=params, headers=world.b.auth)
        assert r.status_code == 200
        page = r.json()
        seen += [w["id"] for w in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 4 and len(set(seen)) == 4  # personal + 3, no duplicates
    assert world.wa not in seen


@pytest.mark.parametrize("cursor", ["garbage", "Zm9vfGJhcg==", "x" * 201])
async def test_tampered_cursor_rejected(world: World, cursor: str) -> None:
    r = await world.a.client.get(
        "/api/v1/workspaces", params={"cursor": cursor}, headers=world.a.auth
    )
    assert r.status_code == 422


async def test_invalid_uuid_path_rejected(world: World) -> None:
    r = await world.a.client.get("/api/v1/workspaces/not-a-uuid", headers=world.a.auth)
    assert r.status_code == 422
