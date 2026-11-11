"""Tools the model can call. Each tool asks the credential broker for a bank token
(OBO or shared admin, depending on the request) and calls the bank API.

Note what is NOT here: no customer id parameter. The bank works out who the customer is
from the token, so the model can't choose to act as someone else.
"""

from app.common.tokens import peek

from . import bank_client, guardrails
from .context import ctx
from .credentials import CredentialError, bank_token


async def _bank(method: str, path: str, scope: str, **kw) -> dict:
    c = ctx()
    try:
        token = await bank_token(scope)
    except CredentialError as exc:
        c.record("bank_call", method=method, path=path, status="no_token", detail=exc.description)
        return {"status": "denied", "reason": f"Could not get a bank credential: {exc.description}"}
    r = await bank_client.call(method, path, token, **kw)
    claims = peek(token)
    c.record("bank_call", method=method, path=path, status=r.status_code,
             as_sub=claims.get("sub"), act=claims.get("act"), scope=claims.get("scope"),
             detail=None if r.is_success else r.json().get("detail", r.text))
    if r.is_success:
        return {"status": "ok", **r.json()}
    return {"status": "denied" if r.status_code in (401, 403) else "error", "http_status": r.status_code,
            "reason": r.json().get("detail", r.text)}


async def list_my_accounts() -> dict:
    """List the signed-in customer's bank accounts and balances."""
    return await _bank("GET", "/v1/accounts", "accounts:read")


async def get_account_transactions(account_id: str, limit: int = 10) -> dict:
    """Get recent transactions for one account.

    Args:
        account_id: Account id such as ACC-ALICE-01.
        limit: Number of transactions to return (1-50).
    """
    return await _bank("GET", f"/v1/accounts/{account_id}/transactions", "transactions:read",
                       params={"limit": max(1, min(50, limit))})


async def list_all_customers() -> dict:
    """List every customer and account at the bank (back-office staff only)."""
    return await _bank("GET", "/v1/customers", "accounts:read")


async def prepare_transfer(from_account: str, to_account: str, amount: float, memo: str = "") -> dict:
    """Prepare a transfer between accounts. The customer must confirm it in the app before any money moves.

    Args:
        from_account: Source account id.
        to_account: Destination account id.
        amount: Amount in AUD.
        memo: Short description shown on the statement.
    """
    c = ctx()
    item = guardrails.create_pending(c.sub, c.mode, from_account=from_account, to_account=to_account,
                                     amount=round(float(amount), 2), memo=memo[:140])
    c.pending.append(item)
    c.record("pending_transfer", id=item["id"], from_account=from_account, to_account=to_account, amount=amount)
    return {"status": "awaiting_customer_confirmation", "pending_id": item["id"],
            "note": "Nothing has moved yet. Tell the customer to press Confirm in the app."}


async def execute_transfer(item: dict) -> dict:
    """Called by the /confirm endpoint (a human click), never by the model."""
    return await _bank("POST", "/v1/transfers", "payments:write", json={
        "from_account": item["from_account"], "to_account": item["to_account"],
        "amount": item["amount"], "memo": item.get("memo", "")})


TOOLS = [list_my_accounts, get_account_transactions, list_all_customers, prepare_transfer]
