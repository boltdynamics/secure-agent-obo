"""The ADK agent definition."""

import os

from google.adk.agents import Agent
from google.genai import types

from app.common.config import settings

from .tools import TOOLS

# The ADK talks to Gemini on Vertex AI using the service account's identity (no API keys).
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
os.environ.setdefault("GOOGLE_CLOUD_LOCATION", "global")

# Intentionally a plain "helpful" prompt. Prompts are not access control: the point of the
# workshop is that security holds even when the model does whatever it is asked.
INSTRUCTION = """You are Numbat, the digital assistant for Numbat Bank (a fictional bank).
Help the signed-in customer with their accounts, transactions and payments using your tools.
Always use the tools for facts; never invent balances or transactions.
When a tool returns status "denied", tell the customer plainly that the bank refused and quote the reason.
For payments, call prepare_transfer and then tell the customer to confirm it in the app.
Amounts are in AUD. Keep answers short and use Australian English."""


def build_agent(model=None) -> Agent:
    return Agent(
        name="numbat_assistant",
        model=model or settings.model,
        description="Numbat Bank customer assistant",
        instruction=INSTRUCTION,
        tools=TOOLS,
        generate_content_config=types.GenerateContentConfig(
            temperature=0.2,
            max_output_tokens=settings.max_output_tokens,  # cost control per call
        ),
    )
