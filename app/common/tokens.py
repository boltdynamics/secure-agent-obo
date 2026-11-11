"""JWT signing (auth server) and verification (bank API, agent)."""

import base64
import hashlib
import json
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def _b64url_uint(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class SigningKey:
    """RSA key used by the auth server. Loaded from Secret Manager in the cloud."""

    def __init__(self, pem: str = ""):
        if pem:
            self._key = serialization.load_pem_private_key(pem.encode(), password=None)
        else:
            # Local development only: an ephemeral key, regenerated on every restart.
            self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        numbers = self._key.public_key().public_numbers()
        self.public_jwk = {"kty": "RSA", "n": _b64url_uint(numbers.n), "e": _b64url_uint(numbers.e)}
        thumb = json.dumps(self.public_jwk, sort_keys=True, separators=(",", ":")).encode()
        self.kid = base64.urlsafe_b64encode(hashlib.sha256(thumb).digest()).rstrip(b"=").decode()[:16]

    def sign(self, claims: dict[str, Any]) -> str:
        return jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": self.kid})

    def jwks(self) -> dict:
        return {"keys": [{**self.public_jwk, "kid": self.kid, "use": "sig", "alg": "RS256"}]}

    @property
    def private_key(self):
        return self._key


class TokenError(Exception):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


class TokenVerifier:
    """Validates RS256 JWTs against the issuer's JWKS (cached, refreshed on unknown kid)."""

    def __init__(self, issuer: str, fetch_jwks: Callable[[], dict] | None = None, ttl: int = 300):
        self.issuer = issuer
        self._fetch = fetch_jwks or (lambda: httpx.get(f"{issuer}/jwks.json", timeout=5).json())
        self._ttl = ttl
        self._keys: dict[str, Any] = {}
        self._loaded_at = 0.0
        self._lock = threading.Lock()

    def _refresh(self) -> None:
        jwks = self._fetch()
        self._keys = {k["kid"]: jwt.PyJWK(k).key for k in jwks.get("keys", [])}
        self._loaded_at = time.time()

    def _key_for(self, kid: str):
        with self._lock:
            if kid not in self._keys or time.time() - self._loaded_at > self._ttl:
                self._refresh()
            if kid not in self._keys:
                raise TokenError("unknown signing key")
            return self._keys[kid]

    def verify(self, token: str, audience: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
            key = self._key_for(header.get("kid", ""))
            return jwt.decode(
                token,
                key,
                algorithms=["RS256"],  # never accept "none" or HS256 here
                audience=audience,
                issuer=self.issuer,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
                leeway=10,
            )
        except TokenError:
            raise
        except jwt.ExpiredSignatureError as exc:
            raise TokenError("token expired") from exc
        except jwt.InvalidAudienceError as exc:
            raise TokenError("token audience is not this service") from exc
        except jwt.PyJWTError as exc:
            raise TokenError(f"invalid token: {exc}") from exc


def bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise TokenError("missing bearer token")
    return authorization.split(" ", 1)[1].strip()


def peek(token: str) -> dict[str, Any]:
    """Decode WITHOUT verification. Only for showing claims in the demo inspector."""
    return jwt.decode(token, options={"verify_signature": False})


def scopes_of(claims: dict) -> set[str]:
    return set(str(claims.get("scope", "")).split())
