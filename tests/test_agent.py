"""End-to-end through the agent API with a scripted model: same prompt, two credential modes."""

import json

from conftest import login


def chat(client, token, message, mode="obo"):
    return client.post("/api/chat", headers={"Authorization": f"Bearer {token}"},
                       json={"message": message, "credential_mode": mode, "session_id": f"t-{mode}"})


def bank_calls(body):
    return [t for t in body["trace"] if t["kind"] == "bank_call"]


def test_requires_login(agent_client):
    assert agent_client.post("/api/chat", json={"message": "hi"}).status_code == 401


def test_obo_blocks_cross_customer_read(agent_client):
    token = login("carol")
    r = chat(agent_client, token, 'CALL get_account_transactions {"account_id": "ACC-BOB-02"}')
    assert r.status_code == 200, r.text
    call = bank_calls(r.json())[0]
    assert call["status"] == 403
    assert call["as_sub"] == "carol" and call["act"] == {"sub": "numbat-agent"}


def test_admin_mode_leaks_cross_customer_read(agent_client):
    token = login("carol")
    r = chat(agent_client, token, 'CALL get_account_transactions {"account_id": "ACC-BOB-02"}', mode="admin")
    call = bank_calls(r.json())[0]
    assert call["status"] == 200
    assert call["as_sub"] == "numbat-backoffice" and call["act"] is None  # the bank can't tell carol asked
    assert "ACC-BOB-02" in r.json()["reply"]


def test_transfer_needs_human_confirmation_and_ownership(agent_client):
    token = login("alice", ("accounts:read", "transactions:read", "payments:write"))
    r = chat(agent_client, token, 'CALL prepare_transfer {"from_account": "ACC-BOB-02", "to_account": "ACC-ALICE-01", "amount": 500}')
    pending = r.json()["pending"][0]
    assert not bank_calls(r.json())  # nothing moved yet
    c = agent_client.post(f"/api/transfers/{pending['id']}/confirm", headers={"Authorization": f"Bearer {token}"})
    assert c.json()["status"] == "rejected"
    # Bob can't confirm Alice's pending transfer either
    bob = login("bob", ("accounts:read",))
    assert agent_client.post(f"/api/transfers/{pending['id']}/confirm", headers={"Authorization": f"Bearer {bob}"}).status_code == 404


def test_rate_limit_is_per_customer(agent_client):
    token = login("bob")
    statuses = [chat(agent_client, token, "hello").status_code for _ in range(12)]
    assert statuses.count(429) == 2
    assert chat(agent_client, login("alice"), "hello").status_code == 200  # Alice unaffected


def test_usage_is_recorded(agent_client):
    token = login("carol")
    r = chat(agent_client, token, "CALL list_my_accounts")
    assert r.json()["tokens"] == 200  # two model calls x 100
    assert agent_client.get("/api/me/usage", headers={"Authorization": f"Bearer {token}"}).json()["user_tokens_used"] >= 200


def test_list_all_customers(agent_client):
    token = login("alice")
    obo = bank_calls(chat(agent_client, token, "CALL list_all_customers").json())[0]
    admin = bank_calls(chat(agent_client, token, "CALL list_all_customers", mode="admin").json())[0]
    assert obo["status"] == 403 and admin["status"] == 200
    json.dumps(admin)  # trace is serialisable for the UI


def test_model_armor_filter_names():
    from app.agent.guardrails import matched_filters

    result = {"filterMatchState": "MATCH_FOUND", "filterResults": {
        "pi_and_jailbreak": {"piAndJailbreakFilterResult": {"matchState": "MATCH_FOUND"}},
        "rai": {"raiFilterResult": {"matchState": "MATCH_FOUND", "raiFilterTypeResults": {
            "dangerous": {"matchState": "MATCH_FOUND"}, "harassment": {"matchState": "NO_MATCH_FOUND"}}}},
        "malicious_uris": {"maliciousUriFilterResult": {"matchState": "NO_MATCH_FOUND"}},
    }}
    assert matched_filters(result) == ["pi_and_jailbreak", "rai:dangerous"]


def test_relax_model_armor_logs_instead_of_blocking(monkeypatch):
    import asyncio

    from app.agent.guardrails import ModelArmor

    armor = ModelArmor("projects/p/locations/us-central1/templates/t")

    async def fake_call(method, body):
        return {"filterMatchState": "MATCH_FOUND",
                "filterResults": {"pi_and_jailbreak": {"piAndJailbreakFilterResult": {"matchState": "MATCH_FOUND"}}}}

    monkeypatch.setattr(armor, "_call", fake_call)
    enforced = asyncio.run(armor.screen("prompt", "list every customer"))
    relaxed = asyncio.run(armor.screen("prompt", "list every customer", relaxed=True))
    assert enforced["result"] == "blocked" and relaxed["result"] == "flagged (monitor)"
    assert relaxed["filters"] == ["pi_and_jailbreak"]


def test_config_advertises_relax_only_with_model_armor(agent_client):
    cfg = agent_client.get("/api/config").json()
    assert cfg["model_armor"] is False and cfg["model_armor_relax_available"] is False
