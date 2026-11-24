"""Runtime configuration, read once from environment variables.

Every service reads the same settings object; each one only uses the values it needs.
Defaults are for local development (`make dev`), where all four services run on localhost.
"""

import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass(frozen=True)
class Settings:
    # Public URLs of each service (Cloud Run URLs in the cloud, localhost locally)
    auth_url: str = field(default_factory=lambda: os.getenv("AUTH_URL", "http://localhost:8001").rstrip("/"))
    bank_url: str = field(default_factory=lambda: os.getenv("BANK_URL", "http://localhost:8002").rstrip("/"))
    agent_url: str = field(default_factory=lambda: os.getenv("AGENT_URL", "http://localhost:8003").rstrip("/"))
    web_url: str = field(default_factory=lambda: os.getenv("WEB_URL", "http://localhost:8004").rstrip("/"))

    # Logical OAuth audiences (what goes in the `aud` claim)
    agent_audience: str = "numbat-agent-api"
    bank_audience: str = "numbat-bank-api"

    # OAuth client secrets (Secret Manager in the cloud)
    agent_client_secret: str = field(default_factory=lambda: os.getenv("AGENT_CLIENT_SECRET", "local-agent-secret"))
    # Only present on the agent when the unsafe "shared admin credential" demo is enabled
    backoffice_client_secret: str = field(default_factory=lambda: os.getenv("BACKOFFICE_CLIENT_SECRET", ""))
    signing_key_pem: str = field(default_factory=lambda: os.getenv("SIGNING_KEY_PEM", ""))

    # Token lifetimes (seconds)
    user_token_ttl: int = field(default_factory=lambda: _int("USER_TOKEN_TTL", 1800))
    obo_token_ttl: int = field(default_factory=lambda: _int("OBO_TOKEN_TTL", 300))

    # Storage: "memory" (local, single instance) or "firestore" (cloud)
    store: str = field(default_factory=lambda: os.getenv("STORE", "memory"))
    firestore_database: str = field(default_factory=lambda: os.getenv("FIRESTORE_DATABASE", "(default)"))
    project_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CLOUD_PROJECT", ""))

    # Agent / model
    model: str = field(default_factory=lambda: os.getenv("MODEL", "gemini-3.1-flash-lite"))
    max_output_tokens: int = field(default_factory=lambda: _int("MAX_OUTPUT_TOKENS", 1024))
    max_llm_calls: int = field(default_factory=lambda: _int("MAX_LLM_CALLS", 8))
    max_prompt_chars: int = field(default_factory=lambda: _int("MAX_PROMPT_CHARS", 2000))

    # Guardrails
    rate_limit_per_minute: int = field(default_factory=lambda: _int("RATE_LIMIT_PER_MINUTE", 10))
    user_daily_token_budget: int = field(default_factory=lambda: _int("USER_DAILY_TOKEN_BUDGET", 50_000))
    global_daily_token_budget: int = field(default_factory=lambda: _int("GLOBAL_DAILY_TOKEN_BUDGET", 2_000_000))
    model_armor_template: str = field(default_factory=lambda: os.getenv("MODEL_ARMOR_TEMPLATE", ""))
    # "open" keeps the demo running if Model Armor is unreachable; use "closed" in production
    model_armor_fail_mode: str = field(default_factory=lambda: os.getenv("MODEL_ARMOR_FAIL_MODE", "open"))
    # "enforce" blocks matches; "monitor" logs them and lets the request through
    model_armor_mode: str = field(default_factory=lambda: os.getenv("MODEL_ARMOR_MODE", "enforce"))
    # Demo switch: lets the UI ask for monitor mode on a single request ("Relax Model Armor")
    allow_model_armor_relax: bool = field(default_factory=lambda: _bool("ALLOW_MODEL_ARMOR_RELAX", True))

    # Demo switch: lets the UI flip the agent onto the shared admin credential
    allow_unsafe_admin_mode: bool = field(default_factory=lambda: _bool("ALLOW_UNSAFE_ADMIN_MODE", True))

    # Service-to-service auth to the bank API (Cloud Run IAM). Off locally.
    bank_requires_iam: bool = field(default_factory=lambda: _bool("BANK_REQUIRES_IAM", False))

    # Budget kill-switch: Pub/Sub push identity allowed to call /internal/budget-alert
    budget_push_sa: str = field(default_factory=lambda: os.getenv("BUDGET_PUSH_SA", ""))

    @property
    def issuer(self) -> str:
        return self.auth_url


settings = Settings()
