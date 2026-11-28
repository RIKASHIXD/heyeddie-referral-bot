"""Configuration loaded from environment / .env file."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


def _ids(name: str) -> set[int]:
    result: set[int] = set()
    for part in os.environ.get(name, "").split(","):
        part = part.strip()
        if part.isdigit():
            result.add(int(part))
    return result


class Config:
    bot_token: str = os.environ.get("BOT_TOKEN", "").strip()
    allowed_user_ids: set[int] = _ids("ALLOWED_USER_IDS")
    referral_link: str = os.environ.get("REFERRAL_LINK", "").strip()
    mailtm_domain: str = os.environ.get("MAILTM_DOMAIN", "").strip()

    auto_import: bool = _bool("AUTO_IMPORT", True)
    poll_interval: float = _float("POLL_INTERVAL", 2.5)
    code_timeout: int = _int("CODE_TIMEOUT", 180)
    import_timeout: int = _int("IMPORT_TIMEOUT", 420)
    import_poll: float = _float("IMPORT_POLL", 5.0)
    delay_between: float = _float("DELAY_BETWEEN_ACCOUNTS", 8.0)
    parallel_workers: int = max(1, min(5, _int("PARALLEL_WORKERS", 3)))
    stagger: float = _float("STAGGER_SECONDS", 5.0)
    max_per_run: int = _int("MAX_ACCOUNTS_PER_RUN", 10)
    domain_retries: int = _int("DOMAIN_RETRIES", 8)

    db_path: Path = ROOT / os.environ.get("DB_PATH", "data/accounts.db")
    sample_wav: Path = ROOT / os.environ.get("SAMPLE_WAV", "assets/sample_speech.wav")

    app_base = "https://app.heyeddie.ai"
    mailtm_base = "https://api.mail.tm"
    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )


config = Config()
