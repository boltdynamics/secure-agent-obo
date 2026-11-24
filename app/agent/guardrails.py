"""Guardrails that run before and after the model: kill switch, rate limit, token budgets,
Model Armor and pending (human-confirmed) transfers.

State lives in Firestore on Cloud Run so limits hold across every instance.
"""

import datetime as dt
import threading
import time
import uuid
from dataclasses import dataclass

import httpx

from app.common.audit import audit
from app.common.config import settings


def _today() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")


class MemoryGuardStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}
        self._kill = {"enabled": False, "reason": ""}
        self._pending: dict[str, dict] = {}

    def incr(self, key: str, amount: int = 1) -> int:
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + amount
            return self._counters[key]

    def get(self, key: str) -> int:
        return self._counters.get(key, 0)

    def kill_switch(self) -> dict:
        return dict(self._kill)

    def set_kill_switch(self, enabled: bool, reason: str) -> None:
        self._kill = {"enabled": enabled, "reason": reason}

    def put_pending(self, item: dict) -> None:
        self._pending[item["id"]] = item

    def get_pending(self, pid: str) -> dict | None:
        return self._pending.get(pid)

    def update_pending(self, pid: str, **fields) -> None:
        self._pending[pid].update(fields)


class FirestoreGuardStore:
    def __init__(self, project: str, database: str):
        from google.cloud import firestore

        self._fs = firestore
        self.db = firestore.Client(project=project or None, database=database)

    def incr(self, key: str, amount: int = 1) -> int:
        ref = self.db.collection("guard_counters").document(key)
        ref.set({"n": self._fs.Increment(amount), "updated": self._fs.SERVER_TIMESTAMP}, merge=True)
        return int(ref.get().to_dict().get("n", 0))

    def get(self, key: str) -> int:
        d = self.db.collection("guard_counters").document(key).get()
        return int(d.to_dict().get("n", 0)) if d.exists else 0

    def kill_switch(self) -> dict:
        d = self.db.collection("guard_config").document("kill_switch").get()
        return d.to_dict() if d.exists else {"enabled": False, "reason": ""}

    def set_kill_switch(self, enabled: bool, reason: str) -> None:
        self.db.collection("guard_config").document("kill_switch").set(
            {"enabled": enabled, "reason": reason, "updated": self._fs.SERVER_TIMESTAMP})

    def put_pending(self, item: dict) -> None:
        self.db.collection("pending_transfers").document(item["id"]).set(item)

    def get_pending(self, pid: str) -> dict | None:
        d = self.db.collection("pending_transfers").document(pid).get()
        return d.to_dict() if d.exists else None

    def update_pending(self, pid: str, **fields) -> None:
        self.db.collection("pending_transfers").document(pid).update(fields)


store = (FirestoreGuardStore(settings.project_id, settings.firestore_database)
         if settings.store == "firestore" else MemoryGuardStore())


@dataclass
class Blocked(Exception):
    status: int
    code: str
    message: str
    retry_after: int | None = None


# ---------------------------------------------------------------- pre-model checks


def check_kill_switch() -> None:
    ks = store.kill_switch()
    if ks.get("enabled"):
        raise Blocked(503, "kill_switch", f"The assistant is paused: {ks.get('reason') or 'budget exceeded'}")


def check_rate_limit(sub: str) -> dict:
    window = int(time.time() // 60)
    n = store.incr(f"rl_{sub}_{window}")
    remaining = max(0, settings.rate_limit_per_minute - n)
    if n > settings.rate_limit_per_minute:
        audit("agent", "rate_limited", severity="WARNING", sub=sub, count=n)
        raise Blocked(429, "rate_limited", f"Slow down: {settings.rate_limit_per_minute} requests per minute.",
                      retry_after=60 - int(time.time() % 60))
    return {"limit": settings.rate_limit_per_minute, "remaining": remaining}


def usage(sub: str) -> dict:
    day = _today()
    return {
        "user_tokens_used": store.get(f"tok_{day}_{sub}"),
        "user_token_budget": settings.user_daily_token_budget,
        "global_tokens_used": store.get(f"tok_{day}_global"),
        "global_token_budget": settings.global_daily_token_budget,
    }


def check_budget(sub: str) -> dict:
    u = usage(sub)
    if u["user_tokens_used"] >= u["user_token_budget"]:
        audit("agent", "budget_exceeded", severity="WARNING", sub=sub, budget_scope="user", **u)
        raise Blocked(429, "user_budget", "You have used today's assistant allowance. It resets at 00:00 UTC.")
    if u["global_tokens_used"] >= u["global_token_budget"]:
        audit("agent", "budget_exceeded", severity="ERROR", sub=sub, budget_scope="global", **u)
        raise Blocked(503, "global_budget", "The assistant has reached its daily budget.")
    return u


def record_tokens(sub: str, tokens: int) -> None:
    if tokens:
        day = _today()
        store.incr(f"tok_{day}_{sub}", tokens)
        store.incr(f"tok_{day}_global", tokens)


# ---------------------------------------------------------------- Model Armor


class ModelArmor:
    """Screens prompts and responses for prompt injection, jailbreaks, harmful content,
    sensitive data and malicious URLs. Template is created by Terraform."""

    def __init__(self, template: str):
        self.template = template  # projects/P/locations/L/templates/T
        self._creds = None

    @property
    def enabled(self) -> bool:
        return bool(self.template)

    def _token(self) -> str:
        import google.auth
        import google.auth.transport.requests

        if self._creds is None:
            self._creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if not self._creds.valid:
            self._creds.refresh(google.auth.transport.requests.Request())
        return self._creds.token

    async def _call(self, method: str, body: dict) -> dict:
        location = self.template.split("/locations/")[1].split("/")[0]
        url = f"https://modelarmor.{location}.rep.googleapis.com/v1/{self.template}:{method}"
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.post(url, json=body, headers={"Authorization": f"Bearer {self._token()}"})
        r.raise_for_status()
        return r.json().get("sanitizationResult", {})

    async def screen(self, kind: str, text: str, relaxed: bool = False) -> dict:
        """relaxed=True: monitor this request only (log matches, don't block). Demo switch."""
        monitor = settings.model_armor_mode == "monitor" or relaxed
        if not self.enabled:
            return {"check": f"model_armor_{kind}", "result": "disabled"}
        method, body = (("sanitizeUserPrompt", {"userPromptData": {"text": text}}) if kind == "prompt"
                        else ("sanitizeModelResponse", {"modelResponseData": {"text": text}}))
        try:
            result = await self._call(method, body)
        except Exception as exc:  # noqa: BLE001
            audit("agent", "model_armor_error", severity="ERROR", error=str(exc), fail_mode=settings.model_armor_fail_mode)
            if settings.model_armor_fail_mode == "closed":
                raise Blocked(503, "model_armor_unavailable", "Safety screening is unavailable, try again shortly.")
            return {"check": f"model_armor_{kind}", "result": "error (fail-open)"}
        matched = result.get("filterMatchState") == "MATCH_FOUND"
        filters = matched_filters(result)
        if matched:
            audit("agent", "model_armor_match", severity="WARNING", kind=kind, filters=filters,
                  mode="monitor" if monitor else "enforce", relaxed_by_user=relaxed)
        if matched and monitor:
            # Monitor mode: record the match but let the request through (how you'd roll out a new filter)
            return {"check": f"model_armor_{kind}", "result": "flagged (monitor)", "filters": filters}
        return {"check": f"model_armor_{kind}", "result": "blocked" if matched else "pass", "filters": filters}


def matched_filters(result: dict) -> list[str]:
    """Names of the Model Armor filters that matched, e.g. ['pi_and_jailbreak'] or ['rai:dangerous']."""
    def matched(obj) -> bool:  # careful: "NO_MATCH_FOUND" contains "MATCH_FOUND"
        if isinstance(obj, dict):
            return obj.get("matchState") == "MATCH_FOUND" or any(matched(v) for v in obj.values())
        return isinstance(obj, list) and any(matched(v) for v in obj)

    names = []
    for name, wrapper in (result.get("filterResults") or {}).items():
        if not matched(wrapper):
            continue
        inner = next(iter(wrapper.values()), {}) if isinstance(wrapper, dict) else {}
        subtypes = [k for k, v in (inner.get("raiFilterTypeResults") or {}).items()
                    if isinstance(v, dict) and v.get("matchState") == "MATCH_FOUND"]
        names.extend(f"{name}:{s}" for s in subtypes) if subtypes else names.append(name)
    return names


model_armor = ModelArmor(settings.model_armor_template)


# ---------------------------------------------------------------- pending transfers (human in the loop)


def create_pending(sub: str, mode: str, **transfer) -> dict:
    item = {"id": f"PT-{uuid.uuid4().hex[:10]}", "sub": sub, "mode": mode, "status": "awaiting_confirmation",
            "created": time.time(), **transfer}
    store.put_pending(item)
    audit("agent", "transfer_prepared", sub=sub, mode=mode, pending_id=item["id"], **transfer)
    return item
