"""Device/account identity discovery and privacy-safe fact annotation.

Devin does not store an explicit account column in sessions.db. Account
attribution therefore uses two local, privacy-preserving evidence sources:

* devin.unleash.launchFlags for the currently active user/account/org composite;
* desktopShell localSessionAnnotations.<org-or-no-account> for historical
  session → organization mapping.

The result is a best-effort dimension. Opaque ids are used for aggregation;
display labels omit email addresses by design.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import sqlite3
from typing import Any

from .config import DEVICE_ID_ENV, DEVICE_LABEL_ENV, load_local_config
from .timeutil import UTC, iso_utc

UNKNOWN_ACCOUNT_KEY = "unknown-account"
NO_ACCOUNT_KEY = "no-devin-account"
UNSET_DEVICE_ID = "unknown-device"

_ACCOUNT_PART_RE = re.compile(r"(?<![A-Za-z0-9])(user|account|org)-([0-9a-f]{16,})(?![A-Za-z0-9])", re.IGNORECASE)
_EMAIL_RE = re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$")


@dataclass(frozen=True)
class DeviceIdentity:
    device_id: str
    device_label: str
    hostname: str
    source: str


@dataclass
class IdentityContext:
    device: DeviceIdentity
    active_account_key: str | None = None
    accounts: dict[str, dict[str, Any]] = field(default_factory=dict)
    session_scopes: dict[str, str] = field(default_factory=dict)

    def account_for_session(self, session_id: str | None) -> tuple[str, str]:
        scope = self.session_scopes.get(str(session_id or ""))
        if scope == NO_ACCOUNT_KEY:
            return NO_ACCOUNT_KEY, "session-annotation"
        if scope and scope.startswith("org-"):
            active = self.accounts.get(self.active_account_key or "")
            if active and active.get("org_id") == scope:
                return self.active_account_key or scope, "session-annotation"
            return scope, "session-annotation"
        if self.active_account_key:
            return self.active_account_key, "active-fallback"
        return UNKNOWN_ACCOUNT_KEY, "unknown"


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()


def stable_event_key(kind: str, device_id: str, source_key: str) -> str:
    """Build a collision-resistant global key for a locally observed fact."""
    return _sha256_text(f"{kind}\0{device_id}\0{source_key}")


def _machine_fallback_id() -> str:
    hostname = platform.node() or "unknown-host"
    home = str(Path.home())
    return "machine-" + _sha256_text(f"{hostname}|{home}")[:16]


def resolve_device_identity(
    devin_db_path: str | Path | None = None,
    device_id_override: str | None = None,
    device_label_override: str | None = None,
) -> DeviceIdentity:
    config = load_local_config()
    hostname = platform.node() or "unknown-host"
    device_id = (
        device_id_override
        or os.environ.get(DEVICE_ID_ENV)
        or config.get("device_id")
        or None
    )
    source = "override" if device_id else "machine-fallback"

    if not device_id:
        candidates: list[Path] = []
        if devin_db_path:
            db_path = Path(devin_db_path)
            if db_path.parent.name == "cli":
                candidates.append(db_path.parent.parent / "cli" / "installation_id")
            candidates.append(db_path.parent / "installation_id")
        candidates.append(Path.home() / "AppData" / "Roaming" / "Devin" / "cli" / "installation_id")
        for path in candidates:
            try:
                value = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if value:
                device_id = "devin-install-" + value
                source = "devin-installation-id"
                break
    if not device_id:
        device_id = _machine_fallback_id()

    label = (
        device_label_override
        or os.environ.get(DEVICE_LABEL_ENV)
        or config.get("device_label")
        or hostname
    )
    return DeviceIdentity(str(device_id), str(label), hostname, source)


def _devin_root_from_db_path(devin_db_path: str | Path | None) -> Path:
    if devin_db_path:
        path = Path(devin_db_path)
        if path.parent.name == "cli":
            return path.parent.parent
    return Path.home() / "AppData" / "Roaming" / "Devin"


def _connect_readonly(path: Path) -> sqlite3.Connection:
    """Open Devin state read-only; never snapshot it because it contains auth material."""
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    return conn


def _json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _parse_composite_account(value: Any) -> dict[str, str] | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    parts: dict[str, str] = {}
    for match in _ACCOUNT_PART_RE.finditer(text):
        parts[match.group(1).lower()] = f"{match.group(1).lower()}-{match.group(2).lower()}"
    if not parts:
        return None
    return {
        "account_key": text,
        "user_id": parts.get("user"),
        "team_account_id": parts.get("account"),
        "org_id": parts.get("org"),
    }


def _short_id(value: str | None) -> str:
    if not value:
        return "unknown"
    if len(value) <= 18:
        return value
    prefix, _, rest = value.partition("-")
    if prefix in {"user", "org", "account"} and rest:
        return f"{prefix}-{rest[:8]}"
    return value[:16]


def sanitize_account_label(identity_text: Any, user_id: str | None, org_id: str | None, fallback_key: str) -> str:
    """Build a human label without persisting email addresses."""
    text = str(identity_text or "").strip()
    team = ""
    if text:
        pieces = [piece.strip() for piece in text.split(" - ", 1)]
        if len(pieces) == 2:
            first, second = pieces
            team = second if _EMAIL_RE.match(first) and second else first
        elif not _EMAIL_RE.match(text):
            team = text
    if team:
        subject = _short_id(user_id or org_id or fallback_key)
        return f"{team} · {subject}"
    if user_id and org_id:
        return f"{_short_id(user_id)} · {_short_id(org_id)}"
    return _short_id(user_id or org_id or fallback_key)


def _empty_account(account_key: str, label: str | None = None) -> dict[str, Any]:
    return {
        "account_key": account_key,
        "user_id": None,
        "team_account_id": None,
        "org_id": None,
        "account_label": label or _short_id(account_key),
    }


def read_account_catalog(devin_db_path: str | Path | None = None) -> tuple[str | None, dict[str, dict[str, Any]], dict[str, str]]:
    root = _devin_root_from_db_path(devin_db_path)
    state_path = root / "User" / "globalStorage" / "state.vscdb"
    accounts: dict[str, dict[str, Any]] = {}
    session_scopes: dict[str, str] = {}
    active_account_key: str | None = None
    active_parts: dict[str, str] | None = None
    plan_by_user: dict[str, dict[str, Any]] = {}

    if not state_path.exists():
        return None, accounts, session_scopes

    conn = None
    try:
        conn = _connect_readonly(state_path)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT key, value FROM ItemTable").fetchall()
    except (OSError, sqlite3.Error):
        return None, accounts, session_scopes
    finally:
        if conn is not None:
            conn.close()

    for row in rows:
        key = str(row["key"] or "")
        value = row["value"]
        obj = _json_value(value)
        if key == "devin.unleash.launchFlags" and isinstance(obj, dict):
            active_parts = _parse_composite_account(obj.get("account"))
        elif key.startswith("windsurf.reactSettings.cachedPlanInfoData:") and isinstance(obj, dict):
            user_id = key.rsplit(":", 1)[-1] or None
            if user_id:
                plan_by_user[user_id] = obj
        elif key.startswith("devin.desktopShell.localSessionAnnotations."):
            scope = key.rsplit(".", 1)[-1]
            if isinstance(obj, dict):
                for entry_key in obj:
                    session_id = str(entry_key).rsplit("/", 1)[-1]
                    if session_id:
                        session_scopes[session_id] = scope

    if active_parts:
        active_account_key = active_parts["account_key"]
        user_id = active_parts.get("user_id")
        org_id = active_parts.get("org_id")
        plan = plan_by_user.get(user_id or "", {})
        accounts[active_account_key] = {
            "account_key": active_account_key,
            "user_id": user_id,
            "team_account_id": active_parts.get("team_account_id"),
            "org_id": org_id,
            "account_label": sanitize_account_label(
                plan.get("accountIdentityText"),
                user_id,
                org_id,
                active_account_key,
            ),
        }

    # Keep user-only account entries as evidence of previous/other logins. They
    # are useful even when the local cache cannot prove which org each login used.
    for user_id, plan in plan_by_user.items():
        key = user_id
        if active_account_key and accounts.get(active_account_key, {}).get("user_id") == user_id:
            continue
        accounts.setdefault(
            key,
            {
                "account_key": key,
                "user_id": user_id,
                "team_account_id": None,
                "org_id": None,
                "account_label": sanitize_account_label(plan.get("accountIdentityText"), user_id, None, key),
            },
        )

    # Org scopes appearing in annotations can still be aggregated even if the
    # exact user composite is no longer present in the active launch flags.
    for scope in sorted(set(session_scopes.values())):
        if scope == NO_ACCOUNT_KEY:
            accounts.setdefault(NO_ACCOUNT_KEY, _empty_account(NO_ACCOUNT_KEY, "未登录/本地账号"))
        elif scope.startswith("org-"):
            active = accounts.get(active_account_key or "")
            if active and active.get("org_id") == scope:
                continue
            accounts.setdefault(
                scope,
                {
                    "account_key": scope,
                    "user_id": None,
                    "team_account_id": None,
                    "org_id": scope,
                    "account_label": _short_id(scope),
                },
            )
    return active_account_key, accounts, session_scopes


def build_identity_context(
    devin_db_path: str | Path | None = None,
    device_id_override: str | None = None,
    device_label_override: str | None = None,
) -> IdentityContext:
    device = resolve_device_identity(devin_db_path, device_id_override, device_label_override)
    active, accounts, session_scopes = read_account_catalog(devin_db_path)
    return IdentityContext(device=device, active_account_key=active, accounts=accounts, session_scopes=session_scopes)


def annotate_fact_rows(rows: list[dict[str, Any]], context: IdentityContext, kind: str, source_key_field: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
    output: list[dict[str, Any]] = []
    stats = {
        "session_annotated_rows": 0,
        "active_fallback_rows": 0,
        "unknown_account_rows": 0,
        "no_account_rows": 0,
    }
    for original in rows:
        row = dict(original)
        account_key, attribution = context.account_for_session(row.get("session_id"))
        row["device_id"] = context.device.device_id
        row["account_key"] = account_key
        row["account_attribution"] = attribution
        source_key = str(row.get(source_key_field) or "")
        row["event_key"] = stable_event_key(kind, context.device.device_id, source_key)
        if attribution == "session-annotation":
            stats["session_annotated_rows"] += 1
        elif attribution == "active-fallback":
            stats["active_fallback_rows"] += 1
        elif account_key == NO_ACCOUNT_KEY:
            stats["no_account_rows"] += 1
        else:
            stats["unknown_account_rows"] += 1
        output.append(row)
    return output, stats


def dimension_rows(context: IdentityContext, used_account_keys: set[str] | None = None, now: datetime | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    timestamp = iso_utc(now or datetime.now(UTC))
    device_row = {
        "device_id": context.device.device_id,
        "device_label": context.device.device_label,
        "hostname": context.device.hostname,
        "first_seen_at_utc": timestamp,
        "last_seen_at_utc": timestamp,
    }
    keys = set(context.accounts)
    if used_account_keys:
        keys.update(used_account_keys)
    account_rows: list[dict[str, Any]] = []
    for key in sorted(keys):
        base = dict(context.accounts.get(key) or _empty_account(key, "未登录/本地账号" if key == NO_ACCOUNT_KEY else None))
        base["first_seen_at_utc"] = timestamp
        base["last_seen_at_utc"] = timestamp
        account_rows.append(base)
    return device_row, account_rows
