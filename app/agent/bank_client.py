"""HTTP client for the bank API.

Two credentials on every call:
  Authorization: Bearer <OAuth token>               -> who the customer is (checked by the app)
  X-Serverless-Authorization: Bearer <Google ID>    -> which workload is calling (checked by Cloud Run IAM)
"""

import time

import httpx

from app.common.config import settings

_id_token: tuple[str, float] | None = None


def _google_id_token() -> str:
    global _id_token
    if _id_token and _id_token[1] > time.time() + 60:
        return _id_token[0]
    import google.auth.transport.requests
    import google.oauth2.id_token

    token = google.oauth2.id_token.fetch_id_token(google.auth.transport.requests.Request(), settings.bank_url)
    _id_token = (token, time.time() + 3000)
    return token


async def call(method: str, path: str, token: str, json: dict | None = None, params: dict | None = None) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"}
    if settings.bank_requires_iam:
        headers["X-Serverless-Authorization"] = f"Bearer {_google_id_token()}"
    async with httpx.AsyncClient(timeout=15) as http:
        return await http.request(method, f"{settings.bank_url}{path}", headers=headers, json=json, params=params)
