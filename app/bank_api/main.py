"""Numbat Bank core API (the resource server).

The API never trusts the caller to say who the customer is. It reads the subject from a
signed token and enforces ownership and scopes itself, so a confused or compromised agent
cannot reach another customer's data with an OBO token.

On Cloud Run this service also requires IAM: only the agent's service account may invoke it
(the Google ID token travels in X-Serverless-Authorization, the OAuth token in Authorization).
"""

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from app.common.audit import audit
from app.common.config import settings
from app.common.tokens import TokenError, TokenVerifier, bearer, scopes_of

from .store import InsufficientFunds, make_store

CUSTOMER_TRANSFER_LIMIT = 1000.00

app = FastAPI(title="Numbat Bank - Core API")
store = make_store(settings.store, settings.project_id, settings.firestore_database)
verifier = TokenVerifier(settings.issuer)


class Principal(BaseModel):
    sub: str
    scopes: set[str]
    act: dict | None = None
    client_id: str = ""
    token_use: str = ""
    jti: str = ""

    @property
    def is_admin(self) -> bool:
        return "bank:admin" in self.scopes

    def log_fields(self) -> dict:
        return {"sub": self.sub, "act": self.act, "client_id": self.client_id, "token_use": self.token_use,
                "scope": sorted(self.scopes), "jti": self.jti}


def principal(authorization: str | None = Header(default=None)) -> Principal:
    try:
        claims = verifier.verify(bearer(authorization), audience=settings.bank_audience)
    except TokenError as exc:
        audit("bank", "authn_failed", severity="WARNING", reason=str(exc))
        raise HTTPException(401, str(exc))
    return Principal(sub=claims["sub"], scopes=scopes_of(claims), act=claims.get("act"),
                     client_id=claims.get("client_id", ""), token_use=claims.get("token_use", ""),
                     jti=claims.get("jti", ""))


def deny(p: Principal, action: str, reason: str, resource: str = "") -> HTTPException:
    audit("bank", "authz_denied", severity="WARNING", decision="deny", action=action, resource=resource,
          reason=reason, **p.log_fields())
    return HTTPException(403, reason)


def allow(p: Principal, action: str, resource: str = "", **extra) -> None:
    audit("bank", "authz_allowed", severity="WARNING" if p.is_admin else "INFO", decision="allow",
          action=action, resource=resource, admin_override=p.is_admin, **p.log_fields(), **extra)


def require_scope(p: Principal, scope: str, action: str, resource: str = "") -> None:
    if not p.is_admin and scope not in p.scopes:
        raise deny(p, action, f"token is missing scope '{scope}'", resource)


def owned_account(p: Principal, account_id: str, action: str) -> dict:
    acc = store.account(account_id)
    if not acc:
        raise HTTPException(404, "no such account")
    if not p.is_admin and acc["owner"] != p.sub:
        raise deny(p, action, f"account {account_id} does not belong to '{p.sub}'", account_id)
    return acc


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/v1/accounts")
def list_accounts(p: Principal = Depends(principal)):
    require_scope(p, "accounts:read", "accounts.list")
    rows = store.accounts(None if p.is_admin else p.sub)
    allow(p, "accounts.list", count=len(rows))
    return {"accounts": rows}


@app.get("/v1/accounts/{account_id}/transactions")
def list_transactions(account_id: str, limit: int = Query(10, ge=1, le=50), p: Principal = Depends(principal)):
    require_scope(p, "transactions:read", "transactions.list", account_id)
    owned_account(p, account_id, "transactions.list")
    rows = store.transactions(account_id, limit)
    allow(p, "transactions.list", account_id, count=len(rows))
    return {"account_id": account_id, "transactions": rows}


@app.get("/v1/customers")
def list_customers(p: Principal = Depends(principal)):
    if not p.is_admin:
        raise deny(p, "customers.list", "only back-office staff can list customers")
    allow(p, "customers.list")
    return {"customers": store.customers(), "accounts": store.accounts()}


class TransferIn(BaseModel):
    from_account: str
    to_account: str
    amount: float = Field(gt=0)
    memo: str = Field(default="", max_length=140)


@app.post("/v1/transfers")
def create_transfer(body: TransferIn, p: Principal = Depends(principal)):
    require_scope(p, "payments:write", "transfers.create", body.from_account)
    owned_account(p, body.from_account, "transfers.create")
    if not store.account(body.to_account):
        raise HTTPException(404, "destination account not found")
    if body.from_account == body.to_account:
        raise HTTPException(400, "source and destination are the same")
    if not p.is_admin and body.amount > CUSTOMER_TRANSFER_LIMIT:
        raise deny(p, "transfers.create", f"amount exceeds the {CUSTOMER_TRANSFER_LIMIT:.0f} per-transfer limit")
    try:
        result = store.transfer(body.from_account, body.to_account, round(body.amount, 2), body.memo,
                                initiated_by={"sub": p.sub, "act": p.act, "client_id": p.client_id})
    except InsufficientFunds:
        raise HTTPException(409, "insufficient funds")
    allow(p, "transfers.create", body.from_account, to=body.to_account, amount=body.amount, reference=result["reference"])
    return result
