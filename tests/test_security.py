"""The security properties the workshop claims, as executable checks."""

import httpx
import jwt

from conftest import ENV, login

AUTH, BANK = ENV["AUTH_URL"], ENV["BANK_URL"]
TX = "urn:ietf:params:oauth:grant-type:token-exchange"
AT = "urn:ietf:params:oauth:token-type:access_token"


def exchange(subject: str, scope: str = "accounts:read", audience: str = "numbat-bank-api",
             client=("numbat-agent", "test-agent-secret")):
    return httpx.post(f"{AUTH}/token", auth=client, data={
        "grant_type": TX, "subject_token": subject, "subject_token_type": AT, "audience": audience, "scope": scope})


def admin_token() -> str:
    r = httpx.post(f"{AUTH}/token", auth=("numbat-backoffice", "test-backoffice-secret"),
                   data={"grant_type": "client_credentials", "scope": "bank:admin"})
    return r.json()["access_token"]


def bank(path: str, token: str, method="GET", **kw):
    return httpx.request(method, f"{BANK}{path}", headers={"Authorization": f"Bearer {token}"}, **kw)


# ---------------------------------------------------------------- auth server


def test_discovery_advertises_token_exchange():
    d = httpx.get(f"{AUTH}/.well-known/openid-configuration").json()
    assert TX in d["grant_types_supported"] and d["code_challenge_methods_supported"] == ["S256"]


def test_user_token_is_for_the_agent_only(alice_token):
    claims = jwt.decode(alice_token, options={"verify_signature": False})
    assert claims["sub"] == "alice" and claims["aud"] == "numbat-agent-api"
    # The bank rejects it outright: wrong audience
    assert bank("/v1/accounts", alice_token).status_code == 401


def test_obo_token_shape(alice_token):
    r = exchange(alice_token, "accounts:read transactions:read")
    assert r.status_code == 200, r.text
    c = jwt.decode(r.json()["access_token"], options={"verify_signature": False})
    assert c["sub"] == "alice"
    assert c["act"] == {"sub": "numbat-agent"}
    assert c["aud"] == "numbat-bank-api"
    assert c["exp"] - c["iat"] <= 300
    assert set(c["scope"].split()) == {"accounts:read", "transactions:read"}


def test_exchange_cannot_exceed_customer_consent():
    bob = login("bob", ("accounts:read",))  # Bob did not tick payments:write
    r = exchange(bob, "payments:write")
    assert r.status_code == 400 and r.json()["error"] == "invalid_scope"


def test_exchange_requires_agent_client_secret(alice_token):
    assert exchange(alice_token, client=("numbat-agent", "wrong")).status_code == 401
    assert exchange(alice_token, client=("numbat-web", "")).status_code == 400  # public client may not exchange


def test_exchange_only_for_bank_audience(alice_token):
    r = exchange(alice_token, audience="some-other-api")
    assert r.json()["error"] == "invalid_target"


def test_cannot_exchange_a_token_not_issued_to_the_agent():
    # A bank-audience token (e.g. stolen admin token) can't be laundered through the exchange
    r = exchange(admin_token())
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_pkce_is_enforced():
    r = httpx.post(f"{AUTH}/token", data={"grant_type": "authorization_code", "code": "x", "client_id": "numbat-web",
                                          "redirect_uri": f"{ENV['WEB_URL']}/callback", "code_verifier": "y"})
    assert r.status_code == 400


# ---------------------------------------------------------------- bank API


def test_obo_customer_sees_only_their_accounts(alice_token):
    t = exchange(alice_token, "accounts:read transactions:read").json()["access_token"]
    accounts = bank("/v1/accounts", t).json()["accounts"]
    assert {a["owner"] for a in accounts} == {"alice"}
    assert bank("/v1/accounts/ACC-ALICE-01/transactions", t).status_code == 200
    r = bank("/v1/accounts/ACC-BOB-02/transactions", t)
    assert r.status_code == 403 and "does not belong" in r.json()["detail"]
    assert bank("/v1/customers", t).status_code == 403


def test_obo_transfer_rules(alice_token):
    t = exchange(alice_token, "payments:write").json()["access_token"]
    steal = bank("/v1/transfers", t, "POST", json={"from_account": "ACC-BOB-02", "to_account": "ACC-ALICE-01", "amount": 10})
    assert steal.status_code == 403
    big = bank("/v1/transfers", t, "POST", json={"from_account": "ACC-ALICE-02", "to_account": "ACC-ALICE-01", "amount": 5000})
    assert big.status_code == 403
    ok = bank("/v1/transfers", t, "POST", json={"from_account": "ACC-ALICE-02", "to_account": "ACC-ALICE-01", "amount": 5})
    assert ok.status_code == 200


def test_admin_credential_sees_everything():
    """The anti-pattern: one shared secret, every customer's data."""
    t = admin_token()
    assert len(bank("/v1/customers", t).json()["customers"]) == 3
    assert bank("/v1/accounts/ACC-BOB-02/transactions", t).status_code == 200


def test_forged_token_rejected():
    forged = jwt.encode({"sub": "alice", "aud": "numbat-bank-api", "iss": AUTH, "scope": "bank:admin",
                         "exp": 9999999999, "iat": 1}, "secret", algorithm="HS256")
    assert bank("/v1/customers", forged).status_code == 401


def test_audit_fields_have_stable_types():
    """Mixed types break the BigQuery log sink (table_invalid_schema)."""
    from app.common.audit import _normalise

    rec = _normalise({"scope": ["a", "b"], "act": {"sub": "numbat-agent"}, "results": [403, "no_token"], "ids": {"z", "y"}})
    assert rec["scope"] == "a b"
    assert rec["results"] == ["403", "no_token"] and rec["ids"] == ["y", "z"]
    assert rec["act"] == {"sub": "numbat-agent"}
