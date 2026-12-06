"""Configuration settings for WebPilot AI."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


@dataclass
class Settings:
    """Runtime settings for WebPilot AI backend and browser automation."""

    app_name: str = "WebPilot AI"
    host: str = os.getenv("WEBPILOT_HOST", "127.0.0.1")
    port: int = int(os.getenv("WEBPILOT_PORT", "8000"))
    db_path: Path = Path(os.getenv("WEBPILOT_DB_PATH", str(BASE_DIR / "data" / "webpilot.db")))
    artifacts_dir: Path = Path(os.getenv("WEBPILOT_ARTIFACTS_DIR", str(BASE_DIR / "data" / "artifacts")))

    # LLM provider config
    llm_provider: str = os.getenv("WEBPILOT_LLM_PROVIDER", "auto")  # auto | gemini | openai | anthropic | openai_compatible | local
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    anthropic_model: str = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-20250514")

    openai_compatible_base_url: str = os.getenv("OPENAI_COMPATIBLE_BASE_URL", "http://127.0.0.1:11434/v1")
    openai_compatible_api_key: str = os.getenv("OPENAI_COMPATIBLE_API_KEY", "")
    openai_compatible_model: str = os.getenv("OPENAI_COMPATIBLE_MODEL", "llama3.2-vision")

    # Optional official Google Custom Search JSON API (for CAPTCHA-free search discovery)
    google_cse_api_key: str = os.getenv("GOOGLE_CSE_API_KEY", "")
    google_cse_cx: str = os.getenv("GOOGLE_CSE_CX", "")

    # Browser config
    browser_channel: Optional[str] = os.getenv("WEBPILOT_BROWSER_CHANNEL", "msedge") or None
    browser_headless: bool = os.getenv("WEBPILOT_HEADLESS", "true").lower() in {"1", "true", "yes"}
    default_max_steps: int = int(os.getenv("WEBPILOT_MAX_STEPS", "18"))
    default_max_pages: int = int(os.getenv("WEBPILOT_MAX_PAGES", "5"))
    action_timeout_ms: int = int(os.getenv("WEBPILOT_ACTION_TIMEOUT_MS", "12000"))

    # Runtime override keys (stored in memory only, never persisted or returned in plain text)
    runtime_overrides: dict[str, str] = field(default_factory=dict)

    def ensure_dirs(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)

    def get_effective_provider(self, override: Optional[str] = None) -> str:
        provider = (override or self.runtime_overrides.get("llm_provider") or self.llm_provider or "auto").lower()
        if provider == "auto":
            if self.get_api_key("gemini"):
                return "gemini"
            if self.get_api_key("openai"):
                return "openai"
            if self.get_api_key("anthropic"):
                return "anthropic"
            return "local"
        return provider

    def get_api_key(self, provider: str) -> str:
        key_map = {
            "gemini": self.runtime_overrides.get("gemini_api_key") or self.gemini_api_key,
            "openai": self.runtime_overrides.get("openai_api_key") or self.openai_api_key,
            "anthropic": self.runtime_overrides.get("anthropic_api_key") or self.anthropic_api_key,
            "openai_compatible": self.runtime_overrides.get("openai_compatible_api_key") or self.openai_compatible_api_key,
        }
        return key_map.get(provider, "")

    def get_model(self, provider: str) -> str:
        model_map = {
            "gemini": self.runtime_overrides.get("gemini_model") or self.gemini_model,
            "openai": self.runtime_overrides.get("openai_model") or self.openai_model,
            "anthropic": self.runtime_overrides.get("anthropic_model") or self.anthropic_model,
            "openai_compatible": self.runtime_overrides.get("openai_compatible_model") or self.openai_compatible_model,
            "local": "webpilot-dom-a11y-vision-heuristic",
        }
        return model_map.get(provider, "webpilot-dom-a11y-vision-heuristic")


settings = Settings()
settings.ensure_dirs()
