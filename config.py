"""
config.py — all settings for MOJO AI Assistant, read from .env.
Field names map to env vars case-insensitively (llm_model ← LLM_MODEL).
"""
from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── LLM config (Ollama) ───────────────────────────────────────────────────
    # The model must support tool calling: llama3.1, qwen2.5, mistral-nemo.
    llm_model: str = "llama3.1"
    llm_max_tokens: int = 1024
    # Thinking models (qwen3.5, gemma4, …) reason before answering, which is much
    # slower. Off by default for quick lookups; models without thinking ignore it.
    llm_think: bool = False
    ollama_host: str = "http://127.0.0.1:11434"

    embedding_model: str = "all-MiniLM-L6-v2"

    # ── Vector store ──────────────────────────────────────────────────────────
    chroma_persist_dir: str = "./chroma_db"
    chroma_collection_tickets: str = "mojo_tickets"
    retrieval_top_k: int = 4

    # ── Agent ─────────────────────────────────────────────────────────────────
    agent_max_turns: int = 8

    # ── Inventory ─────────────────────────────────────────────────────────────
    inventory_source: str = "mock"          # mock (demo data) | easyjob (live)
    # easyJOB SQL Server, read-only login. SQLAlchemy URL, e.g.
    # mssql+pyodbc://user:pass@SERVER/DATABASE?driver=ODBC+Driver+18+for+SQL+Server&TrustServerCertificate=yes
    inventory_db_url: str = ""
    # Longest period one availability check may cover (each day is computed by easyJOB).
    inventory_max_days: int = 92

    # Freshdesk v2 API — one account per region (separate domain, key and agents;
    # ticket numbers overlap, so #1107 in DE and #1107 in US are different tickets).
    # DE keeps the original variable names.
    freshdesk_domain: str = ""              # DE, e.g. mojorental.freshdesk.com
    freshdesk_api_key: str = ""
    freshdesk_us_domain: str = ""           # US account; leave empty to run DE-only
    freshdesk_us_api_key: str = ""
    freshdesk_timeout: float = 15.0
    # Which account a signed-in user's questions go to. First match wins:
    #   1. FRESHDESK_US_USERS / FRESHDESK_DE_USERS   (comma-separated emails)
    #   2. FRESHDESK_US_EMAIL_DOMAINS                (e.g. "mojorental.us")
    #   3. the user's Microsoft 365 usage location / country, read once at login
    #      (countries listed in FRESHDESK_US_COUNTRIES → US)
    #   4. FRESHDESK_DEFAULT_REGION
    freshdesk_default_region: str = "DE"
    freshdesk_us_users: str = ""
    freshdesk_de_users: str = ""
    freshdesk_us_email_domains: str = ""
    freshdesk_us_countries: str = "US"

    # ── Web chat + Microsoft 365 login (Entra ID) ─────────────────────────────
    # AUTH_ENABLED=false is for local development only: anyone who can reach
    # the port can then read live ticket data.
    auth_enabled: bool = True
    entra_tenant_id: str = ""               # Directory (tenant) ID
    entra_client_id: str = ""               # Application (client) ID
    entra_client_secret: str = ""           # client secret VALUE (not the secret ID)
    # Must match a Redirect URI on the app registration exactly, e.g.
    # https://ahmed-laptop:8443/auth/callback
    entra_redirect_uri: str = "http://localhost:8000/auth/callback"
    # Optional extra gate: comma-separated email domains allowed in, e.g.
    # "mojorental.com,mojogroup.com". Empty = anyone in the tenant.
    allowed_email_domains: str = ""
    # Signs the session cookie. Any long random string; changing it logs everyone out.
    session_secret: str = ""
    session_max_age_hours: int = 12
    # Optional: lets Postman / n8n call /api/v1/* with header X-API-Key while
    # the browser uses Microsoft login. Empty = disabled.
    internal_api_key: str = ""
    # Messages of earlier conversation sent back to the model on each turn.
    chat_history_messages: int = 6
    chat_log_file: str = "./logs/chat.jsonl"


settings = Settings()
