"""Local configuration loading for device identity and PostgreSQL sync."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

CONFIG_PATH_ENV = "DEVIN_TOKENS_CONFIG"
PG_DSN_ENV = "DEVIN_TOKENS_PG_DSN"
PG_SCHEMA_ENV = "DEVIN_TOKENS_PG_SCHEMA"
PG_PASSWORD_CREDENTIAL_ENV = "DEVIN_TOKENS_PG_PASSWORD_CREDENTIAL"
PG_ENABLED_ENV = "DEVIN_TOKENS_PG_SYNC_ENABLED"
PG_INTERVAL_ENV = "DEVIN_TOKENS_PG_SYNC_INTERVAL_SECONDS"
PG_BATCH_SIZE_ENV = "DEVIN_TOKENS_PG_SYNC_BATCH_SIZE"
PG_PULL_OVERLAP_ENV = "DEVIN_TOKENS_PG_SYNC_PULL_OVERLAP_SEQ"
PG_FULL_RECONCILE_ENV = "DEVIN_TOKENS_PG_SYNC_FULL_RECONCILE_SECONDS"
DEVICE_ID_ENV = "DEVIN_TOKENS_DEVICE_ID"
DEVICE_LABEL_ENV = "DEVIN_TOKENS_DEVICE_LABEL"


@dataclass(frozen=True)
class PgSyncConfig:
    dsn: str | None
    schema: str = "devin_tokens"
    enabled: bool = True
    manage_schema: bool = False
    password_credential: str | None = None
    interval_seconds: int = 30
    batch_size: int = 500
    pull_overlap_seq: int = 100
    full_reconcile_interval_seconds: int = 3600

    @property
    def configured(self) -> bool:
        return bool(self.dsn)


def inject_dsn_credentials(dsn: str, username: str, password: str) -> str:
    """Return a postgresql:// URI DSN with userinfo replaced by the given credentials.

    The input DSN must be a postgresql:// or postgres:// URI; keyword-style DSNs
    are rejected so secrets cannot end up mis-parsed. Username and password are
    percent-encoded, so callers never need to pre-process secret characters.
    """
    parts = urlsplit(dsn)
    if parts.scheme not in {"postgresql", "postgres"}:
        raise ValueError("credential injection requires a postgresql:// URI DSN")
    host = parts.hostname or ""
    if not host:
        raise ValueError("credential injection requires a DSN with a host")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{quote(username, safe='')}:{quote(password, safe='')}@{host}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def default_config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
        return base / "devin-token-analytics" / "config.json"
    base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return base / "devin-token-analytics" / "config.json"


def local_config_path() -> Path:
    return Path(os.environ.get(CONFIG_PATH_ENV, str(default_config_path()))).expanduser()


def load_local_config(path: str | Path | None = None) -> dict[str, Any]:
    config_path = Path(path) if path is not None else local_config_path()
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def write_local_config_updates(updates: dict[str, Any], path: str | Path | None = None) -> Path:
    """Merge non-secret local configuration values.

    The PostgreSQL DSN is normally supplied by the user through this same file or
    an environment variable. This helper only merges keys it is given and never
    writes a DSN by itself.
    """
    config_path = Path(path) if path is not None else local_config_path()
    current = load_local_config(config_path)
    current.update(updates)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return config_path


def parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return default


def parse_int(value: Any, default: int, minimum: int | None = None) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return default
    if minimum is not None:
        result = max(minimum, result)
    return result


def resolve_pg_sync_config(
    cli_dsn: str | None = None,
    cli_schema: str | None = None,
    cli_disabled: bool = False,
    config: dict[str, Any] | None = None,
    cli_manage_schema: bool = False,
    cli_password_credential: str | None = None,
) -> PgSyncConfig:
    local = load_local_config() if config is None else config
    dsn = cli_dsn or os.environ.get(PG_DSN_ENV) or local.get("pg_dsn") or None
    schema = cli_schema or os.environ.get(PG_SCHEMA_ENV) or local.get("pg_schema") or "devin_tokens"
    password_credential = (
        cli_password_credential
        or os.environ.get(PG_PASSWORD_CREDENTIAL_ENV)
        or local.get("pg_password_credential")
        or None
    )
    enabled = not cli_disabled and parse_bool(
        os.environ.get(PG_ENABLED_ENV, local.get("pg_sync_enabled")),
        default=True,
    )
    manage_schema = cli_manage_schema
    interval = parse_int(
        os.environ.get(PG_INTERVAL_ENV, local.get("pg_sync_interval_seconds")),
        30,
        minimum=5,
    )
    batch_size = parse_int(os.environ.get(PG_BATCH_SIZE_ENV, local.get("pg_sync_batch_size")), 500, minimum=1)
    overlap = parse_int(os.environ.get(PG_PULL_OVERLAP_ENV, local.get("pg_sync_pull_overlap_seq")), 100, minimum=0)
    reconcile = parse_int(os.environ.get(PG_FULL_RECONCILE_ENV, local.get("pg_sync_full_reconcile_interval_seconds")), 3600, minimum=60)
    return PgSyncConfig(
        dsn=str(dsn) if dsn else None,
        schema=str(schema),
        enabled=enabled,
        manage_schema=manage_schema,
        password_credential=str(password_credential) if password_credential else None,
        interval_seconds=interval,
        batch_size=batch_size,
        pull_overlap_seq=overlap,
        full_reconcile_interval_seconds=reconcile,
    )
