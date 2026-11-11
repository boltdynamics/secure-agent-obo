"""Test harness: real auth server + bank API on localhost, agent in-process with a scripted fake LLM.

No Google Cloud access needed, so CI can prove the security properties on every push.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
ENV = {
    "AUTH_URL": "http://127.0.0.1:18001",
    "BANK_URL": "http://127.0.0.1:18002",
    "AGENT_URL": "http://127.0.0.1:18003",
    "WEB_URL": "http://127.0.0.1:18004",
    "AGENT_CLIENT_SECRET": "test-agent-secret",
    "BACKOFFICE_CLIENT_SECRET": "test-backoffice-secret",
    "RATE_LIMIT_PER_MINUTE": "10",
    "STORE": "memory",
}
os.environ.update(ENV)


def _start(module: str, port: int, signing_pem: str):
    env = {**os.environ, "SIGNING_KEY_PEM": signing_pem}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", f"app.{module}.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    for _ in range(100):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5).status_code == 200:
                return proc
        except httpx.HTTPError:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError(f"{module} did not start: {proc.stderr.read().decode()}")


@pytest.fixture(scope="session", autouse=True)
def services():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    procs = [_start("auth_server", 18001, pem), _start("bank_api", 18002, pem)]
    yield
    for p in procs:
        p.terminate()


def login(username: str, grant: tuple[str, ...] = ("accounts:read", "transactions:read")) -> str:
    """Drive the real authorization-code + PKCE flow and return the access token."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    auth = ENV["AUTH_URL"]
    redirect = f"{ENV['WEB_URL']}/callback"
    r = httpx.post(f"{auth}/authorize", data={
        "username": username, "password": f"{username}-demo", "client_id": "numbat-web", "redirect_uri": redirect,
        "code_challenge": challenge, "state": "s", "nonce": "n",
        "scope": "openid profile agent:chat accounts:read transactions:read payments:write",
        "granted": list(grant),
    })
    assert r.status_code == 303, r.text
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    t = httpx.post(f"{auth}/token", data={"grant_type": "authorization_code", "code": code, "client_id": "numbat-web",
                                         "redirect_uri": redirect, "code_verifier": verifier})
    assert t.status_code == 200, t.text
    return t.json()["access_token"]


@pytest.fixture
def alice_token():
    return login("alice", ("accounts:read", "transactions:read", "payments:write"))


# ---------------------------------------------------------------- scripted LLM

from google.adk.models import BaseLlm, LlmResponse  # noqa: E402
from google.genai import types  # noqa: E402


class ScriptedLlm(BaseLlm):
    """User says 'CALL tool {json}'. The fake model emits that function call, then echoes the result."""

    model: str = "scripted"

    async def generate_content_async(self, llm_request, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        last = llm_request.contents[-1]
        usage = types.GenerateContentResponseUsageMetadata(total_token_count=100)
        fr = next((p.function_response for p in last.parts if p.function_response), None)
        if fr:
            text = "RESULT " + json.dumps(fr.response, default=str)
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]), usage_metadata=usage)
            return
        msg = "".join(p.text or "" for p in last.parts)
        m = re.match(r"CALL (\w+)\s*(\{.*\})?", msg)
        if not m:
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="hello")]), usage_metadata=usage)
            return
        call = types.FunctionCall(name=m.group(1), args=json.loads(m.group(2) or "{}"))
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=call)]), usage_metadata=usage)


@pytest.fixture(scope="session")
def agent_client():
    from fastapi.testclient import TestClient

    from app.agent import main as agent_main

    agent_main.runner.agent.model = ScriptedLlm()
    return TestClient(agent_main.app)
