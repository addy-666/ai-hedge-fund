"""Integration tests for GET/PUT /api/config/toggles and GET /api/copilot."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient

from aifund.adapters.clock import FakeClock
from tests.integration.test_api import PASSWORD, client, config_path, login  # noqa: F401


def test_config_toggles_roundtrip_and_reauth_policy(
    client: TestClient,  # noqa: F811
    clock: FakeClock,
) -> None:
    headers = login(client)
    initial = client.get("/api/config/toggles")
    assert initial.status_code == 200
    data = initial.json()
    assert data["decay_enabled"] is False
    assert data["copilot_enabled"] is True
    assert data["bypass_evidence_gates"] is False
    assert data["freeform_include_no_setup"] is False

    # Turning protection flags on/off does NOT require re-auth (per operator request)
    clock.advance(timedelta(minutes=10).total_seconds())
    on = client.put("/api/config/toggles", json={"decay_enabled": True}, headers=headers)
    assert on.status_code == 200
    assert on.json()["changed"] is True
    assert client.get("/api/config/toggles").json()["decay_enabled"] is True

    off = client.put("/api/config/toggles", json={"decay_enabled": False}, headers=headers)
    assert off.status_code == 200
    assert client.get("/api/config/toggles").json()["decay_enabled"] is False

    # Turning bypass_evidence_gates ON still requires fresh password re-auth
    blocked = client.put("/api/config/toggles", json={"bypass_evidence_gates": True}, headers=headers)
    assert blocked.status_code == 403
    assert blocked.json()["detail"].startswith("reauth_required")

    assert client.post("/api/auth/reauth", json={"password": PASSWORD}, headers=headers).status_code == 200
    allowed = client.put("/api/config/toggles", json={"bypass_evidence_gates": True}, headers=headers)
    assert allowed.status_code == 200
    assert client.get("/api/config/toggles").json()["bypass_evidence_gates"] is True


def test_copilot_briefing_qa_and_disabled_toggle(client: TestClient) -> None:  # noqa: F811
    headers = login(client)
    res = client.get("/api/copilot")
    assert res.status_code == 200
    body = res.json()
    assert body["enabled"] is True
    assert "Daily Briefing" in body["markdown"]
    assert body["answer"] is None

    qa = client.get("/api/copilot", params={"q": "What is LLM spend today?"})
    assert qa.status_code == 200
    assert "LLM spend today:" in qa.json()["answer"]

    off = client.put("/api/config/toggles", json={"copilot_enabled": False}, headers=headers)
    assert off.status_code == 200
    disabled = client.get("/api/copilot")
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False
    assert disabled.json()["markdown"] == ""
