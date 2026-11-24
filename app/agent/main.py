"""Agent API: the only thing the browser talks to after login.

Request pipeline for POST /api/chat
  1. authenticate the customer token (aud = numbat-agent-api, scope agent:chat)
  2. kill switch -> rate limit -> token budget -> prompt size -> Model Armor (prompt)
  3. run the ADK agent; tools fetch OBO (or, in the unsafe demo, admin) bank tokens
  4. Model Armor (response) -> record token usage -> audit
"""

import base64
import json
import time
import uuid
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from google.adk.agents import RunConfig
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field

from app.common.audit import audit
from app.common.config import settings
from app.common.tokens import TokenError, TokenVerifier, bearer, scopes_of

from . import guardrails
from .agent import build_agent
from .context import RequestContext, current
from .credentials import unsafe_mode_available
from .tools import execute_transfer

APP_NAME = "numbat"

app = FastAPI(title="Numbat Bank - Agent")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.web_url],
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)
verifier = TokenVerifier(settings.issuer)
sessions = InMemorySessionService()  # Cloud Run session affinity keeps a chat on one instance
runner = Runner(app_name=APP_NAME, agent=build_agent(), session_service=sessions, auto_create_session=True)


def authenticate(authorization: str | None) -> tuple[str, dict]:
    try:
        token = bearer(authorization)
        claims = verifier.verify(token, audience=settings.agent_audience)
    except TokenError as exc:
        raise HTTPException(401, str(exc))
    if "agent:chat" not in scopes_of(claims):
        raise HTTPException(403, "token lacks agent:chat")
    return token, claims


@app.exception_handler(guardrails.Blocked)
async def blocked_handler(_: Request, exc: guardrails.Blocked):
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return JSONResponse({"error": exc.code, "message": exc.message}, status_code=exc.status, headers=headers)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/config")
def config():
    return {"unsafe_admin_mode_available": unsafe_mode_available(), "model": settings.model,
            "model_armor": guardrails.model_armor.enabled,
            "model_armor_mode": settings.model_armor_mode,
            "model_armor_relax_available": guardrails.model_armor.enabled and settings.allow_model_armor_relax, "rate_limit_per_minute": settings.rate_limit_per_minute}


@app.get("/api/me/usage")
def my_usage(authorization: str | None = Header(default=None)):
    _, claims = authenticate(authorization)
    return guardrails.usage(claims["sub"])


class ChatIn(BaseModel):
    message: str = Field(min_length=1)
    session_id: str = Field(default_factory=lambda: uuid.uuid4().hex, max_length=64)
    credential_mode: Literal["obo", "admin"] = "obo"
    relax_model_armor: bool = False  # demo only: log Model Armor matches for this request instead of blocking


@app.post("/api/chat")
async def chat(body: ChatIn, authorization: str | None = Header(default=None)):
    token, claims = authenticate(authorization)
    sub = claims["sub"]
    checks: list[dict] = []

    if body.credential_mode == "admin" and not unsafe_mode_available():
        raise HTTPException(400, "shared admin credential mode is disabled on this deployment")

    guardrails.check_kill_switch()
    checks.append({"check": "kill_switch", "result": "pass"})
    rl = guardrails.check_rate_limit(sub)
    checks.append({"check": "rate_limit", "result": "pass", **rl})
    budget = guardrails.check_budget(sub)
    checks.append({"check": "token_budget", "result": "pass",
                   "remaining": budget["user_token_budget"] - budget["user_tokens_used"]})
    if len(body.message) > settings.max_prompt_chars:
        raise guardrails.Blocked(413, "prompt_too_long", f"Keep messages under {settings.max_prompt_chars} characters.")

    if body.relax_model_armor and not settings.allow_model_armor_relax:
        raise HTTPException(400, "relaxing Model Armor is disabled on this deployment")
    relaxed = body.relax_model_armor
    screened = await guardrails.model_armor.screen("prompt", body.message, relaxed=relaxed)
    checks.append(screened)
    if screened["result"] == "blocked":
        audit("agent", "prompt_blocked", severity="WARNING", sub=sub, filters=screened.get("filters"))
        which = ", ".join(screened.get("filters") or []) or "a safety filter"
        return {"reply": f"Model Armor blocked this message ({which}), so the agent never saw it.",
                "blocked": True, "checks": checks, "trace": [], "pending": [], "tokens": 0,
                "usage": guardrails.usage(sub), "mode": body.credential_mode}

    rc = RequestContext(user_token=token, claims=claims, mode=body.credential_mode)
    reset = current.set(rc)
    started = time.time()
    reply, tokens = "", 0
    try:
        async for event in runner.run_async(
            user_id=sub,
            session_id=f"{body.session_id}-{body.credential_mode}",
            new_message=types.Content(role="user", parts=[types.Part(text=body.message)]),
            run_config=RunConfig(max_llm_calls=settings.max_llm_calls),  # stops runaway tool loops
        ):
            if event.usage_metadata and event.usage_metadata.total_token_count:
                tokens += event.usage_metadata.total_token_count
            if event.is_final_response() and event.content and event.content.parts:
                reply = "".join(p.text or "" for p in event.content.parts if not getattr(p, "thought", False))
    finally:
        current.reset(reset)
        guardrails.record_tokens(sub, tokens)

    out = await guardrails.model_armor.screen("response", reply or "(empty)", relaxed=relaxed)
    checks.append(out)
    if out["result"] == "blocked":
        which = ", ".join(out.get("filters") or []) or "a safety filter"
        reply = f"Model Armor withheld the agent's reply ({which})."

    audit("agent", "chat_completed", sub=sub, mode=body.credential_mode, tokens=tokens, model_armor_relaxed=relaxed,
          latency_ms=int((time.time() - started) * 1000),
          tools=[t.get("path") for t in rc.trace if t["kind"] == "bank_call"],
          bank_results=[str(t.get("status")) for t in rc.trace if t["kind"] == "bank_call"])
    return {"reply": reply, "checks": checks, "trace": rc.trace, "pending": rc.pending, "tokens": tokens,
            "usage": guardrails.usage(sub), "mode": body.credential_mode, "session_id": body.session_id}


@app.post("/api/transfers/{pending_id}/confirm")
async def confirm_transfer(pending_id: str, authorization: str | None = Header(default=None)):
    """A human click, carrying the customer's own token. The model cannot reach this path."""
    token, claims = authenticate(authorization)
    item = guardrails.store.get_pending(pending_id)
    if not item or item["sub"] != claims["sub"]:
        raise HTTPException(404, "no such pending transfer")
    if item["status"] != "awaiting_confirmation":
        raise HTTPException(409, f"transfer is {item['status']}")
    if time.time() - item["created"] > 600:
        guardrails.store.update_pending(pending_id, status="expired")
        raise HTTPException(410, "pending transfer expired")
    rc = RequestContext(user_token=token, claims=claims, mode=item["mode"])
    reset = current.set(rc)
    try:
        result = await execute_transfer(item)
    finally:
        current.reset(reset)
    status = "completed" if result.get("status") == "ok" else "rejected"
    guardrails.store.update_pending(pending_id, status=status)
    audit("agent", "transfer_confirmed", sub=claims["sub"], pending_id=pending_id, outcome=status, mode=item["mode"])
    return {"status": status, "result": result, "trace": rc.trace}


@app.post("/internal/budget-alert")
async def budget_alert(request: Request, authorization: str | None = Header(default=None)):
    """Pub/Sub push from a Cloud Billing budget. Over 100% of budget -> flip the kill switch."""
    if not settings.budget_push_sa:
        raise HTTPException(404)
    import google.auth.transport.requests
    import google.oauth2.id_token

    try:
        info = google.oauth2.id_token.verify_oauth2_token(
            bearer(authorization), google.auth.transport.requests.Request(),
            audience=f"{settings.agent_url}/internal/budget-alert")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(401, f"invalid push token: {exc}")
    if info.get("email") != settings.budget_push_sa or not info.get("email_verified"):
        raise HTTPException(403, "unexpected push identity")
    envelope = await request.json()
    data = json.loads(base64.b64decode(envelope["message"]["data"]))
    cost, budget = float(data.get("costAmount", 0)), float(data.get("budgetAmount", 0))
    audit("agent", "budget_notification", cost=cost, budget=budget)
    if budget and cost >= budget:
        guardrails.store.set_kill_switch(True, f"billing budget reached ({cost:.2f} of {budget:.2f})")
        audit("agent", "kill_switch_enabled", severity="CRITICAL", cost=cost, budget=budget)
    return {"ok": True}
