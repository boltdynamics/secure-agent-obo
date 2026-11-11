"""Numbat Bank authorisation server (OAuth 2.0 / OIDC, deliberately small).

Grants supported:
  * authorization_code + PKCE (S256)      -> the web app logs customers in
  * token-exchange (RFC 8693)             -> the agent gets an On-Behalf-Of token
  * client_credentials                    -> the back-office "admin" client (the anti-pattern)

This is a teaching implementation. Use a real IdP (Identity Platform, Okta, Entra ID,
Auth0, Keycloak...) in production.
"""

import base64
import hashlib
import hmac
import secrets
import time
import uuid
from html import escape
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.common.audit import audit
from app.common.config import settings
from app.common.tokens import SigningKey, TokenError, TokenVerifier, scopes_of

TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"

CUSTOMER_SCOPES = {
    "accounts:read": "See your accounts and balances",
    "transactions:read": "See your transaction history",
    "payments:write": "Prepare payments from your accounts (you still confirm each one)",
}
BASE_SCOPES = {"openid", "profile", "agent:chat"}

# Demo customers. Passwords are shown on the login page on purpose.
USERS = {
    "alice": {"name": "Alice Nguyen", "password": "alice-demo"},
    "bob": {"name": "Bob Okafor", "password": "bob-demo"},
    "carol": {"name": "Carol Jensen", "password": "carol-demo"},
}

CLIENTS = {
    # Public SPA client: no secret, PKCE required, tokens are for the agent API only.
    "numbat-web": {
        "type": "public",
        "redirect_uris": [f"{settings.web_url}/callback"],
        "grant_types": {"authorization_code"},
        "scopes": BASE_SCOPES | set(CUSTOMER_SCOPES),
        "audience": settings.agent_audience,
    },
    # The agent: may ONLY exchange tokens that were issued to it, ONLY for the bank API,
    # and ONLY for scopes the customer already granted.
    "numbat-agent": {
        "type": "confidential",
        "secret": settings.agent_client_secret,
        "grant_types": {TOKEN_EXCHANGE},
        "exchange": {
            "subject_audience": settings.agent_audience,
            "audiences": {settings.bank_audience},
            "scopes": set(CUSTOMER_SCOPES),
        },
    },
    # Back-office batch job credential. Full access to every customer. Should never be in an agent.
    "numbat-backoffice": {
        "type": "confidential",
        "secret": settings.backoffice_client_secret,
        "grant_types": {"client_credentials"},
        "scopes": {"bank:admin"},
        "audience": settings.bank_audience,
    },
}

key = SigningKey(settings.signing_key_pem)
verifier = TokenVerifier(settings.issuer, fetch_jwks=key.jwks)
_used_codes: dict[str, float] = {}  # best-effort replay cache (per instance)

app = FastAPI(title="Numbat Bank - Authorisation Server")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.web_url],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


def oauth_error(error: str, description: str, status: int = 400) -> JSONResponse:
    audit("auth", "token_denied", severity="WARNING", error=error, reason=description)
    return JSONResponse({"error": error, "error_description": description}, status_code=status)


def _now() -> int:
    return int(time.time())


def _issue_access_token(sub: str, aud: str, scope: set[str], client_id: str, ttl: int, extra: dict | None = None) -> tuple[str, dict]:
    now = _now()
    claims = {
        "iss": settings.issuer,
        "sub": sub,
        "aud": aud,
        "scope": " ".join(sorted(scope)),
        "client_id": client_id,
        "iat": now,
        "nbf": now,
        "exp": now + ttl,
        "jti": str(uuid.uuid4()),
        **(extra or {}),
    }
    return key.sign(claims), claims


# ---------------------------------------------------------------- discovery


@app.get("/.well-known/openid-configuration")
@app.get("/.well-known/oauth-authorization-server")
def discovery():
    return {
        "issuer": settings.issuer,
        "authorization_endpoint": f"{settings.auth_url}/authorize",
        "token_endpoint": f"{settings.auth_url}/token",
        "jwks_uri": f"{settings.auth_url}/jwks.json",
        "grant_types_supported": ["authorization_code", "client_credentials", TOKEN_EXCHANGE],
        "response_types_supported": ["code"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": sorted(BASE_SCOPES | set(CUSTOMER_SCOPES) | {"bank:admin"}),
        "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post", "none"],
        "id_token_signing_alg_values_supported": ["RS256"],
    }


@app.get("/jwks.json")
def jwks():
    return key.jwks()


@app.get("/healthz")
def healthz():
    return {"ok": True}


# ---------------------------------------------------------------- authorize (login + consent)


def _validate_authorize(client_id: str, redirect_uri: str, code_challenge: str, method: str) -> str | None:
    client = CLIENTS.get(client_id)
    if not client or "authorization_code" not in client["grant_types"]:
        return "unknown client"
    if redirect_uri not in client["redirect_uris"]:
        return "redirect_uri is not registered for this client"
    if not code_challenge or method != "S256":
        return "PKCE with S256 is required"
    return None


@app.get("/authorize", response_class=HTMLResponse)
def authorize_page(
    client_id: str,
    redirect_uri: str,
    response_type: str = "code",
    scope: str = "",
    state: str = "",
    nonce: str = "",
    code_challenge: str = "",
    code_challenge_method: str = "",
    error: str = "",
):
    problem = _validate_authorize(client_id, redirect_uri, code_challenge, code_challenge_method)
    if problem or response_type != "code":
        return HTMLResponse(f"<h1>Invalid request</h1><p>{escape(problem or 'response_type must be code')}</p>", 400)
    requested = set(scope.split())
    return HTMLResponse(
        login_html(
            hidden={
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "scope": scope,
            },
            requested=requested,
            error=error,
        )
    )


@app.post("/authorize")
def authorize_submit(
    username: str = Form(...),
    password: str = Form(...),
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    code_challenge: str = Form(...),
    scope: str = Form(""),
    state: str = Form(""),
    nonce: str = Form(""),
    granted: list[str] = Form(default=[]),
):
    problem = _validate_authorize(client_id, redirect_uri, code_challenge, "S256")
    if problem:
        return HTMLResponse(f"<h1>Invalid request</h1><p>{escape(problem)}</p>", 400)
    user = USERS.get(username.strip().lower())
    if not user or not hmac.compare_digest(user["password"], password):
        audit("auth", "login_failed", severity="WARNING", username=username)
        params = {
            "client_id": client_id, "redirect_uri": redirect_uri, "scope": scope, "state": state,
            "nonce": nonce, "code_challenge": code_challenge, "code_challenge_method": "S256",
            "error": "Wrong username or password",
        }
        return RedirectResponse(f"/authorize?{urlencode(params)}", status_code=303)

    requested = set(scope.split())
    # Customer scopes only count if the customer ticked them on the consent screen.
    consented = (requested & BASE_SCOPES) | (requested & set(granted) & set(CUSTOMER_SCOPES))
    consented &= CLIENTS[client_id]["scopes"]
    sub = username.strip().lower()
    now = _now()
    code = key.sign({
        "typ": "authorization_code",
        "iss": settings.issuer,
        "aud": settings.issuer,
        "sub": sub,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(sorted(consented)),
        "code_challenge": code_challenge,
        "nonce": nonce,
        "iat": now,
        "exp": now + 60,
        "jti": secrets.token_urlsafe(12),
    })
    audit("auth", "login_succeeded", sub=sub, client_id=client_id, scope=sorted(consented))
    return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=303)


# ---------------------------------------------------------------- token endpoint


def _client_auth(request: Request, form: dict) -> tuple[str, dict] | JSONResponse:
    client_id, secret = form.get("client_id", ""), form.get("client_secret", "")
    header = request.headers.get("authorization", "")
    if header.lower().startswith("basic "):
        try:
            client_id, secret = base64.b64decode(header[6:]).decode().split(":", 1)
        except Exception:
            return oauth_error("invalid_client", "malformed basic auth", 401)
    client = CLIENTS.get(client_id)
    if not client:
        return oauth_error("invalid_client", "unknown client", 401)
    if client["type"] == "confidential" and (
        not client.get("secret") or not hmac.compare_digest(client["secret"], secret)
    ):
        return oauth_error("invalid_client", "client authentication failed", 401)
    return client_id, client


@app.post("/token")
async def token(request: Request):
    form = dict(await request.form())
    grant_type = form.get("grant_type", "")
    authed = _client_auth(request, form)
    if isinstance(authed, JSONResponse):
        return authed
    client_id, client = authed
    if grant_type not in client["grant_types"]:
        return oauth_error("unauthorized_client", f"{client_id} may not use grant {grant_type}")

    if grant_type == "authorization_code":
        return _grant_authorization_code(client_id, client, form)
    if grant_type == TOKEN_EXCHANGE:
        return _grant_token_exchange(client_id, client, form)
    if grant_type == "client_credentials":
        return _grant_client_credentials(client_id, client, form)
    return oauth_error("unsupported_grant_type", grant_type)


def _grant_authorization_code(client_id: str, client: dict, form: dict):
    try:
        code = verifier.verify(form.get("code", ""), audience=settings.issuer)
    except TokenError as exc:
        return oauth_error("invalid_grant", f"bad code: {exc}")
    if code.get("typ") != "authorization_code" or code["client_id"] != client_id:
        return oauth_error("invalid_grant", "code was not issued to this client")
    if code["redirect_uri"] != form.get("redirect_uri"):
        return oauth_error("invalid_grant", "redirect_uri mismatch")
    if code["jti"] in _used_codes:
        return oauth_error("invalid_grant", "code already used")
    verifier_value = form.get("code_verifier", "")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier_value.encode()).digest()).rstrip(b"=").decode()
    if not verifier_value or not hmac.compare_digest(challenge, code["code_challenge"]):
        return oauth_error("invalid_grant", "PKCE verification failed")
    _used_codes[code["jti"]] = code["exp"]
    for jti, exp in list(_used_codes.items()):
        if exp < _now():
            _used_codes.pop(jti, None)

    sub, scope = code["sub"], set(code["scope"].split())
    access, claims = _issue_access_token(
        sub, client["audience"], scope, client_id, settings.user_token_ttl,
        extra={"name": USERS[sub]["name"], "token_use": "user"},
    )
    now = _now()
    id_token = key.sign({
        "iss": settings.issuer, "sub": sub, "aud": client_id, "iat": now, "exp": now + settings.user_token_ttl,
        "nonce": code.get("nonce", ""), "name": USERS[sub]["name"], "preferred_username": sub,
    })
    audit("auth", "token_issued", grant="authorization_code", sub=sub, aud=claims["aud"],
          scope=claims["scope"], client_id=client_id, jti=claims["jti"])
    return {
        "access_token": access, "id_token": id_token, "token_type": "Bearer",
        "expires_in": settings.user_token_ttl, "scope": claims["scope"],
    }


def _grant_token_exchange(client_id: str, client: dict, form: dict):
    """RFC 8693: the agent swaps the customer's token for a narrower OBO token."""
    policy = client["exchange"]
    if form.get("subject_token_type") != ACCESS_TOKEN_TYPE:
        return oauth_error("invalid_request", "subject_token_type must be an access token")
    try:
        # The customer's token must have been issued FOR the agent. A token minted for some
        # other service cannot be laundered through the agent.
        subject = verifier.verify(form.get("subject_token", ""), audience=policy["subject_audience"])
    except TokenError as exc:
        return oauth_error("invalid_grant", f"subject_token rejected: {exc}")

    audience = form.get("audience", "")
    if audience not in policy["audiences"]:
        return oauth_error("invalid_target", f"{client_id} may not get tokens for audience '{audience}'")

    granted = scopes_of(subject) & policy["scopes"]
    requested = set(form.get("scope", "").split()) or granted
    missing = requested - granted
    if missing:
        return oauth_error("invalid_scope", f"customer has not granted: {' '.join(sorted(missing))}")

    # Delegation chain: who is acting for whom. Nest any existing actor (RFC 8693 section 4.1).
    act = {"sub": client_id}
    if "act" in subject:
        act["act"] = subject["act"]
    ttl = max(1, min(settings.obo_token_ttl, int(subject["exp"]) - _now()))
    access, claims = _issue_access_token(
        subject["sub"], audience, requested, client_id, ttl,
        extra={"act": act, "token_use": "obo", "parent_jti": subject.get("jti")},
    )
    audit("auth", "token_issued", grant="token_exchange", sub=claims["sub"], act=act, aud=audience,
          scope=claims["scope"], client_id=client_id, jti=claims["jti"], parent_jti=subject.get("jti"))
    return {
        "access_token": access, "issued_token_type": ACCESS_TOKEN_TYPE, "token_type": "Bearer",
        "expires_in": ttl, "scope": claims["scope"],
    }


def _grant_client_credentials(client_id: str, client: dict, form: dict):
    requested = set(form.get("scope", "").split()) or client["scopes"]
    if not requested <= client["scopes"]:
        return oauth_error("invalid_scope", "scope not allowed for this client")
    access, claims = _issue_access_token(
        client_id, client["audience"], requested, client_id, 900, extra={"token_use": "service"},
    )
    audit("auth", "token_issued", severity="WARNING", grant="client_credentials", sub=client_id,
          aud=claims["aud"], scope=claims["scope"], client_id=client_id, jti=claims["jti"])
    return {"access_token": access, "token_type": "Bearer", "expires_in": 900, "scope": claims["scope"]}


# ---------------------------------------------------------------- login page


def login_html(hidden: dict, requested: set[str], error: str) -> str:
    hidden_inputs = "".join(f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">' for k, v in hidden.items())
    users = "".join(
        f'<button type="button" class="user" onclick="pick(\'{u}\',\'{escape(d["password"])}\')">'
        f'<span class="avatar">{d["name"][0]}</span><span><b>{escape(d["name"])}</b>'
        f'<small>{u} / {escape(d["password"])}</small></span></button>'
        for u, d in USERS.items()
    )
    consent = "".join(
        f'<label class="scope"><input type="checkbox" name="granted" value="{s}" '
        f'{"checked" if s != "payments:write" else ""}><span><code>{s}</code> {escape(desc)}</span></label>'
        for s, desc in CUSTOMER_SCOPES.items() if s in requested
    )
    err = f'<p class="err">{escape(error)}</p>' if error else ""
    return LOGIN_TEMPLATE.format(hidden=hidden_inputs, users=users, consent=consent, error=err)


LOGIN_TEMPLATE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sign in - Numbat Bank</title>
<style>
:root{{--ink:#1d2433;--muted:#5b6475;--line:#dfe3ea;--brand:#b4532a;--bg:#f6f4f0}}
*{{box-sizing:border-box}}body{{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--ink);background:var(--bg);display:grid;place-items:center;min-height:100vh;padding:16px}}
.card{{background:#fff;border:1px solid var(--line);border-radius:14px;max-width:440px;width:100%;padding:28px}}
h1{{font-size:20px;margin:0 0 4px}}.sub{{color:var(--muted);margin:0 0 20px}}
.brand{{display:flex;gap:10px;align-items:center;margin-bottom:18px;font-weight:700;color:var(--brand)}}
.users{{display:grid;gap:8px;margin-bottom:16px}}
.user{{display:flex;gap:12px;align-items:center;text-align:left;border:1px solid var(--line);background:#fff;border-radius:10px;padding:10px 12px;cursor:pointer;font:inherit}}
.user:hover{{border-color:var(--brand)}}.user small{{display:block;color:var(--muted);font-family:ui-monospace,monospace}}
.avatar{{width:32px;height:32px;border-radius:50%;background:#f1e3db;color:var(--brand);display:grid;place-items:center;font-weight:700}}
label{{display:block;font-weight:600;margin:10px 0 4px}}input[type=text],input[type=password]{{width:100%;padding:10px;border:1px solid var(--line);border-radius:8px;font:inherit}}
fieldset{{border:1px solid var(--line);border-radius:10px;margin:16px 0;padding:10px 12px}}legend{{font-weight:600;padding:0 4px}}
.scope{{display:flex;gap:8px;font-weight:400;align-items:flex-start}}.scope code{{background:#f3f4f7;padding:1px 5px;border-radius:4px}}
button.go{{width:100%;padding:11px;border:0;border-radius:8px;background:var(--brand);color:#fff;font:inherit;font-weight:600;cursor:pointer}}
.err{{color:#b42318;background:#fef3f2;padding:8px 10px;border-radius:8px}}.note{{color:var(--muted);font-size:13px;margin-top:14px}}
</style></head><body><form class="card" method="post" action="/authorize">
<div class="brand">&#9679; Numbat Bank</div>
<h1>Sign in</h1><p class="sub">Pick a demo customer, then review what the assistant may do for you.</p>
{error}<div class="users">{users}</div>
<label for="u">Username</label><input id="u" name="username" type="text" autocomplete="username" required>
<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required>
<fieldset><legend>The Numbat assistant is asking to</legend>{consent}</fieldset>
{hidden}<button class="go" type="submit">Sign in and allow</button>
<p class="note">Fictional bank for a workshop. Passwords are shown on purpose.</p>
</form><script>function pick(u,p){{document.getElementById('u').value=u;document.getElementById('p').value=p;}}</script>
</body></html>"""
