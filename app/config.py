"""Settings from environment variables. Business facts live in config/business.toml."""

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


@dataclass
class Settings:
    business_config: Path = ROOT / "config" / "business.toml"
    knowledge_dir: Path = ROOT / "knowledge"
    database_url: str = f"sqlite:///{(ROOT / 'data' / 'frontdesk.db').as_posix()}"
    # AI
    ai_enabled: bool = True
    claude_model: str = "claude-haiku-5-5"
    claude_effort: str = "low"
    daily_budget_usd: float = 1.0
    # limits for the public website chat
    chat_per_minute: int = 12
    chat_per_day: int = 80
    voice_calls_per_day: int = 10
    voice_calls_per_ip_day: int = 2
    voice_max_seconds: int = 150
    # housekeeping
    handoff_release_minutes: int = 0        # 0 = only staff can hand a chat back
    retention_days: int = 0                 # 0 = keep conversations
    admin_token: str = ""
    cors_origins: list[str] = field(default_factory=list)
    # n8n
    n8n_webhook_url: str = ""
    n8n_secret: str = ""                    # shared secret, both directions
    # Google Calendar: {"dr-hale": "calendar-id", ...}
    google_credentials_file: str = ""
    google_calendars: dict[str, str] = field(default_factory=dict)
    # channels
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_api_version: str = "v23.0"
    whatsapp_reminder_template: str = "appointment_reminder"
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    retell_api_key: str = ""
    retell_agent_id: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        d = cls()
        calendars = dict(part.split("=", 1) for part in _env("GOOGLE_CALENDARS").split(",")
                         if "=" in part)
        return cls(
            business_config=Path(_env("BUSINESS_CONFIG", str(d.business_config))),
            knowledge_dir=Path(_env("KNOWLEDGE_DIR", str(d.knowledge_dir))),
            database_url=_env("DATABASE_URL", d.database_url),
            # the Anthropic SDK reads ANTHROPIC_API_KEY itself
            ai_enabled=bool(_env("ANTHROPIC_API_KEY")) and _env("AI_ENABLED", "1") != "0",
            claude_model=_env("CLAUDE_MODEL", d.claude_model),
            claude_effort=_env("CLAUDE_EFFORT", d.claude_effort),
            daily_budget_usd=float(_env("DAILY_BUDGET_USD", "1.0")),
            chat_per_minute=int(_env("CHAT_PER_MINUTE", "12")),
            chat_per_day=int(_env("CHAT_PER_DAY", "80")),
            voice_calls_per_day=int(_env("VOICE_CALLS_PER_DAY", "10")),
            voice_calls_per_ip_day=int(_env("VOICE_CALLS_PER_IP_DAY", "2")),
            voice_max_seconds=int(_env("VOICE_MAX_SECONDS", "150")),
            handoff_release_minutes=int(_env("HANDOFF_RELEASE_MINUTES", "0")),
            retention_days=int(_env("RETENTION_DAYS", "0")),
            admin_token=_env("ADMIN_TOKEN"),
            cors_origins=[o.strip() for o in _env("CORS_ORIGINS").split(",") if o.strip()],
            n8n_webhook_url=_env("N8N_WEBHOOK_URL"),
            n8n_secret=_env("N8N_SECRET"),
            google_credentials_file=_env("GOOGLE_CREDENTIALS_FILE"),
            google_calendars={k.strip(): v.strip() for k, v in calendars.items()},
            whatsapp_token=_env("WHATSAPP_TOKEN"),
            whatsapp_phone_number_id=_env("WHATSAPP_PHONE_NUMBER_ID"),
            whatsapp_verify_token=_env("WHATSAPP_VERIFY_TOKEN"),
            whatsapp_app_secret=_env("WHATSAPP_APP_SECRET"),
            whatsapp_api_version=_env("WHATSAPP_API_VERSION", d.whatsapp_api_version),
            whatsapp_reminder_template=_env("WHATSAPP_REMINDER_TEMPLATE",
                                            d.whatsapp_reminder_template),
            telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
            telegram_webhook_secret=_env("TELEGRAM_WEBHOOK_SECRET"),
            retell_api_key=_env("RETELL_API_KEY"),
            retell_agent_id=_env("RETELL_AGENT_ID"),
        )
