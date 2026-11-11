"""How the agent gets a credential for the bank API.

    obo   -> RFC 8693 token exchange: customer token in, short-lived bank token out
             (sub = the customer, act = the agent, scopes <= what the customer granted)
    admin -> the anti-pattern: a shared back-office client_credentials token with bank:admin
"""

import hashlib
import time

import httpx

from app.common.config import settings
from app.common.tokens import peek

from .context import ctx

TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"

_cache: dict[str, tuple[str, float]] = {}


class CredentialError(Exception):
    def __init__(self, error: str, description: str):
        super().__init__(f"{error}: {description}")
        self.error, self.description = error, description


def _cached(key: str) -> str | None:
    hit = _cache.get(key)
    if hit and hit[1] - 30 > time.time():
        return hit[0]
    _cache.pop(key, None)
    return None


async def _post_token(data: dict, client_id: str, secret: str) -> dict:
    async with httpx.AsyncClient(timeout=10) as http:
        r = await http.post(f"{settings.auth_url}/token", data=data, auth=(client_id, secret))
    body = r.json()
    if r.status_code != 200:
        raise CredentialError(body.get("error", "error"), body.get("error_description", r.text))
    return body


def unsafe_mode_available() -> bool:
    return settings.allow_unsafe_admin_mode and bool(settings.backoffice_client_secret)


async def bank_token(scope: str) -> str:
    """Return a bearer token for the bank API, according to the request's credential mode."""
    c = ctx()
    if c.mode == "admin":
        if not unsafe_mode_available():
            raise CredentialError("disabled", "the shared admin credential is not configured on this agent")
        key = "admin"
        token = _cached(key)
        if not token:
            body = await _post_token({"grant_type": "client_credentials", "scope": "bank:admin"},
                                     "numbat-backoffice", settings.backoffice_client_secret)
            token = body["access_token"]
            _cache[key] = (token, time.time() + body["expires_in"])
            c.record("credential", mode="admin", grant="client_credentials", claims=peek(token))
        return token

    key = hashlib.sha256(f"{c.user_token}|{scope}".encode()).hexdigest()
    token = _cached(key)
    if token:
        return token
    try:
        body = await _post_token({
            "grant_type": TOKEN_EXCHANGE,
            "subject_token": c.user_token,
            "subject_token_type": ACCESS_TOKEN_TYPE,
            "audience": settings.bank_audience,
            "scope": scope,
        }, "numbat-agent", settings.agent_client_secret)
    except CredentialError as exc:
        c.record("credential", mode="obo", grant="token_exchange", scope=scope, error=exc.error,
                 description=exc.description)
        raise
    token = body["access_token"]
    _cache[key] = (token, time.time() + body["expires_in"])
    c.record("credential", mode="obo", grant="token_exchange", scope=scope, claims=peek(token))
    return token
