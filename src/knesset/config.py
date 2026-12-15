"""Settings from .env, plus compute-device detection."""

from functools import cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    # The repo's .env wherever the process starts (notebooks run in notebooks/); a .env in the
    # working directory overrides it. In containers the variables come from compose.
    model_config = SettingsConfigDict(env_file=(ROOT / ".env", ".env"), extra="ignore")

    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "knesset"
    postgres_password: str = "change-me-postgres"
    etl_password: str = "change-me-etl"
    agent_ro_password: str = "change-me-agent"
    ui_app_password: str = "change-me-ui"

    phoenix_url: str = "http://localhost:6006"
    phoenix_public_url: str = ""  # for links people open (docker: phoenix_url is the service name)
    # Langfuse Cloud receives the same traces when both keys are set (never logged)
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_base_url: str = "https://cloud.langfuse.com"
    # A2A (Phase 8): AGENT_<NAME>_MODE=local|a2a; the token is the agent's bearer secret
    agent_analyst_mode: str = "local"
    agent_researcher_mode: str = "local"
    agent_analyst_url: str = "http://127.0.0.1:9101"
    agent_researcher_url: str = "http://127.0.0.1:9102"
    agent_analyst_token: str = ""
    agent_researcher_token: str = ""
    # LangSmith (optional): LangChain/LangGraph trace there when these are set; .env only
    langsmith_tracing: bool = False
    langsmith_api_key: str = ""
    langsmith_project: str = "knesset-agents"
    langsmith_endpoint: str = ""  # e.g. https://eu.api.smith.langchain.com for the EU region

    odata_concurrency: int = 8

    anthropic_api_key: str = ""  # .env only; never logged
    openai_api_key: str = ""  # .env only; never logged (optional: model matrix)
    enrich_model: str = "claude-haiku-5-5"
    topic_budget_usd: float = 10.0  # hard cap for all topic labeling (teacher + clusters)

    # Agents (Phase 7, PLAN.md §7): models per agent, and per-question limits
    agent_max_cost_usd: float = 0.5  # per question, all agents together
    agent_max_steps: int = 12  # agent turns per question: an orchestrator step or a specialist task
    agent_timeout_s: float = 150.0

    # UI (Phase 9): defaults for new users and the admin's monthly alert (Chainlit itself reads
    # CHAINLIT_AUTH_SECRET from .env)
    ui_daily_questions: int = 20
    ui_monthly_budget_usd: float = 5.0
    ui_alert_monthly_usd: float = 30.0  # all users together

    # Alerts to the admin (Phase 11): Telegram and/or email; .env only, never logged
    alert_telegram_token: str = ""
    alert_telegram_chat_id: str = ""
    alert_smtp_host: str = ""
    alert_smtp_port: int = 587
    alert_smtp_user: str = ""
    alert_smtp_password: str = ""
    alert_email_from: str = ""
    alert_email_to: str = ""

    soffice: str = "soffice"  # LibreOffice binary (in the app image; on macOS the .app path)
    soffice_workers: int = 4

    backup_dir: Path = Path("backups")  # knesset backup (Phase 12)
    backup_keep: int = 4  # newest backups kept

    log_dir: Path = Path("logs")
    log_retention_days: int = 90

    scope_knessets: str = "25,26"
    device: str = "auto"

    def dsn(self, user: str = "etl") -> str:
        password = {"etl": self.etl_password, "ui_app": self.ui_app_password}.get(
            user, self.agent_ro_password
        )
        return f"postgresql://{user}:{password}@{self.db_host}:{self.db_port}/{self.db_name}"

    @property
    def knessets(self) -> list[int]:
        return [int(k) for k in self.scope_knessets.split(",") if k.strip()]


@cache
def settings() -> Settings:
    return Settings()


def detect_device(preferred: str = "auto") -> str:
    """Return 'mps', 'cuda' or 'cpu'. Falls back to cpu when torch is not installed."""
    if preferred != "auto":
        return preferred
    try:
        import torch
    except ImportError:
        return "cpu"
    if torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"
