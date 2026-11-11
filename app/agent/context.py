"""Per-request context.

The customer's token lives in a ContextVar, NOT in the prompt or the ADK session state.
The model never sees a credential, so it can't leak one or be talked into swapping it.
"""

import contextvars
from dataclasses import dataclass, field
from typing import Any, Literal

Mode = Literal["obo", "admin"]


@dataclass
class RequestContext:
    user_token: str
    claims: dict[str, Any]
    mode: Mode = "obo"
    trace: list[dict] = field(default_factory=list)
    pending: list[dict] = field(default_factory=list)

    @property
    def sub(self) -> str:
        return self.claims["sub"]

    def record(self, kind: str, **data) -> None:
        self.trace.append({"kind": kind, **data})


current: contextvars.ContextVar[RequestContext] = contextvars.ContextVar("numbat_request")


def ctx() -> RequestContext:
    return current.get()
