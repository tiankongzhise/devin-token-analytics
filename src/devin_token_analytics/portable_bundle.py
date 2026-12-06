"""Generate portable migration bundles for second-device Windows installs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any
from urllib.parse import urlsplit

from .config import local_config_path

TRANSFER_FILENAME = "devin-token-analytics-pg-credentials-transfer.md"
MANIFEST_FILENAME = "bundle-manifest.json"
TEMPLATE_FILENAMES = (
    "export-pg-credentials.cmd",
    "import-pg-credentials.cmd",
    "install-config.cmd",
    "install-webui-shortcut.cmd",
    "install-webui-shortcut-portable.ps1",
    "start-webui-portable.ps1",
    "PORTABLE_README.md",
)
BASE_OUTPUT_FILENAMES = (
    "devin-tokens.exe",
    "pg-cred-migrate.exe",
    "config.json",
    "icon.ico",
    *TEMPLATE_FILENAMES,
    MANIFEST_FILENAME,
)
MIN_PASSPHRASE_CHARS = 12
MAX_JSON_BODY_BYTES = 16_384


class PortableBundleError(ValueError):
    """User-correctable portable bundle generation failure."""


@dataclass(frozen=True)
class PortableBundleSources:
    devin_exe: Path
    pg_cred_migrate_exe: Path
    config_json: Path
    icon_ico: Path
    template_dir: Path

    @classmethod
    def default(cls) -> "PortableBundleSources":
        resource_root = _resource_root()
        if getattr(sys, "frozen", False):
            main_exe = Path(sys.executable).resolve()
        else:
            main_exe = resource_root / "dist" / "devin-tokens.exe"

        pg_candidates = []
        override = os.environ.get("DEVIN_TOKENS_PG_CRED_MIGRATE")
        if override:
            pg_candidates.append(Path(override).expanduser())
        pg_candidates.append(main_exe.parent / "pg-cred-migrate.exe")
        pg_candidates.append(resource_root / "dist" / "pg-cred-migrate.exe")
        pg_exe = next((path for path in pg_candidates if path.is_file()), pg_candidates[0])

        return cls(
            devin_exe=main_exe,
            pg_cred_migrate_exe=pg_exe,
            config_json=local_config_path(),
            icon_ico=resource_root / "assets" / "icon.ico",
            template_dir=resource_root / "templates" / "portable",
        )


def _resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parents[2]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def resolve_output_dir(raw_path: str) -> Path:
    text = str(raw_path or "").strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1].strip()
    if not text:
        raise PortableBundleError("输出文件夹地址不能为空")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise PortableBundleError("输出文件夹必须是绝对路径")
    if path == Path(path.anchor):
        raise PortableBundleError("输出文件夹不能是文件系统根目录")
    if path.exists() and not path.is_dir():
        raise PortableBundleError("输出路径已存在且不是文件夹")
    return path


def validate_portable_config(config_path: Path) -> dict[str, Any]:
    if not config_path.is_file():
        raise PortableBundleError(f"缺少本机非秘密配置文件：{config_path}")
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PortableBundleError("本机配置文件不存在或不是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise PortableBundleError("本机配置文件顶层必须是 JSON object")

    sensitive_key_parts = ("password", "passwd", "secret", "token", "api_key", "apikey", "authorization")

    def walk(value: Any, key_path: tuple[str, ...] = ()) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                key_text = str(key).lower()
                if key_text != "pg_password_credential" and any(part in key_text for part in sensitive_key_parts):
                    raise PortableBundleError(f"配置文件含有疑似秘密字段：{key}")
                walk(child, key_path + (str(key),))
            return
        if not isinstance(value, str) or not key_path:
            return
        key = key_path[-1].lower()
        if re.search(r"pgacl_at_[A-Za-z0-9_-]+", value):
            raise PortableBundleError("配置文件含有 pgacl token 形状的值，不能复制")
        if re.search(r"(?i)\b(password|passwd|pwd)\s*=", value):
            raise PortableBundleError("配置文件含有 password 形状的值，不能复制")
        if key in {"pg_dsn", "dsn"} or value.lower().startswith(("postgresql://", "postgres://")):
            try:
                parts = urlsplit(value)
            except ValueError as exc:
                raise PortableBundleError("PostgreSQL DSN 不是有效 URI") from exc
            if parts.scheme in {"postgresql", "postgres"} and (parts.username is not None or parts.password is not None):
                raise PortableBundleError("PostgreSQL DSN 含有 userinfo；只允许复制无用户名/密码的 DSN")

    walk(payload)
    return payload


def _copy_file(source: Path, target: Path, label: str) -> None:
    if not source.is_file():
        raise PortableBundleError(f"缺少{label}：{source}")
    try:
        if target.exists() and os.path.samefile(source, target):
            return
    except OSError:
        pass
    try:
        shutil.copy2(source, target)
    except OSError as exc:
        raise PortableBundleError(f"复制{label}失败：{exc}") from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _redact(text: str, passphrase: str) -> str:
    if passphrase:
        text = text.replace(passphrase, "[redacted]")
    return text[-1200:]


def _export_credentials(pg_exe: Path, transfer_path: Path, passphrase: str, overwrite: bool) -> None:
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_CHARS:
        raise PortableBundleError(f"迁移口令至少需要 {MIN_PASSPHRASE_CHARS} 个字符")
    command = [
        str(pg_exe),
        "export",
        "--output",
        str(transfer_path),
        "--passphrase-stdin",
    ]
    if overwrite:
        command.append("--overwrite")
    kwargs: dict[str, Any] = {
        "input": passphrase.encode("utf-8") + b"\n",
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": 90,
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(command, **kwargs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PortableBundleError(f"凭据迁移工具执行失败：{exc}") from exc
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", errors="replace")
        stdout = completed.stdout.decode("utf-8", errors="replace")
        detail = _redact((stderr or stdout).strip(), passphrase) or f"exit code {completed.returncode}"
        raise PortableBundleError(f"加密凭据迁移包生成失败：{detail}")


def _write_manifest(output_dir: Path, filenames: list[str], credential_status: str) -> None:
    entries = {}
    for name in sorted(filenames):
        path = output_dir / name
        if not path.is_file():
            continue
        entries[name] = {
            "size": path.stat().st_size,
            "sha256": _sha256(path),
        }
    payload = {
        "format": "devin-token-analytics-portable-bundle",
        "version": 1,
        "created_at_utc": _utc_now(),
        "credential_transfer": credential_status,
        "files": entries,
    }
    (output_dir / MANIFEST_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def create_portable_bundle(
    output_dir: str,
    credential_passphrase: str = "",
    include_credentials: bool = True,
    overwrite: bool = False,
    sources: PortableBundleSources | None = None,
) -> dict[str, Any]:
    """Create a copyable portable bundle without analytics data or plaintext secrets."""
    sources = sources or PortableBundleSources.default()
    target_dir = resolve_output_dir(output_dir)
    validate_portable_config(sources.config_json)
    if include_credentials and (not isinstance(credential_passphrase, str) or len(credential_passphrase) < MIN_PASSPHRASE_CHARS):
        raise PortableBundleError(f"迁移口令至少需要 {MIN_PASSPHRASE_CHARS} 个字符")

    expected_names = list(BASE_OUTPUT_FILENAMES)
    if include_credentials:
        expected_names.append(TRANSFER_FILENAME)
    conflicts = sorted(name for name in expected_names if (target_dir / name).exists())
    if conflicts and not overwrite:
        raise PortableBundleError("输出文件夹已存在同名生成文件：" + ", ".join(conflicts) + "；请勾选覆盖或更换目录")

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PortableBundleError(f"无法创建输出文件夹：{exc}") from exc

    if not sources.template_dir.is_dir():
        raise PortableBundleError(f"缺少便携模板目录：{sources.template_dir}")
    for name in TEMPLATE_FILENAMES:
        if not (sources.template_dir / name).is_file():
            raise PortableBundleError(f"缺少便携模板文件：{name}")

    existing_transfer_path = target_dir / TRANSFER_FILENAME
    warnings: list[str] = []

    with tempfile.TemporaryDirectory(prefix=f".{target_dir.name}.bundle-", dir=str(target_dir.parent)) as staging_name:
        staging_dir = Path(staging_name)
        _copy_file(sources.devin_exe, staging_dir / "devin-tokens.exe", "主程序二进制 dist/devin-tokens.exe")
        _copy_file(sources.pg_cred_migrate_exe, staging_dir / "pg-cred-migrate.exe", "凭据迁移二进制 dist/pg-cred-migrate.exe")
        _copy_file(sources.config_json, staging_dir / "config.json", "本机非秘密配置文件")
        _copy_file(sources.icon_ico, staging_dir / "icon.ico", "图标 assets/icon.ico")
        for name in TEMPLATE_FILENAMES:
            _copy_file(sources.template_dir / name, staging_dir / name, f"便携模板 {name}")

        staged_transfer_path = staging_dir / TRANSFER_FILENAME
        publish_transfer = False
        if include_credentials:
            _export_credentials(sources.pg_cred_migrate_exe, staged_transfer_path, credential_passphrase, overwrite=True)
            credential_status = "created"
            publish_transfer = True
        elif existing_transfer_path.is_file():
            _copy_file(existing_transfer_path, staged_transfer_path, "已有加密凭据迁移包")
            credential_status = "preserved_existing"
        else:
            credential_status = "not_included"
            warnings.append("未包含加密凭据迁移包；第二台设备需要先导入凭据，或重新生成时启用凭据导出")

        output_names = [name for name in BASE_OUTPUT_FILENAMES if name != MANIFEST_FILENAME]
        if staged_transfer_path.is_file():
            output_names.append(TRANSFER_FILENAME)
        _write_manifest(staging_dir, output_names, credential_status)
        output_names.append(MANIFEST_FILENAME)

        publish_names = [name for name in output_names if name != TRANSFER_FILENAME or publish_transfer]
        for name in publish_names:
            _copy_file(staging_dir / name, target_dir / name, f"生成文件 {name}")

    return {
        "ok": True,
        "output_dir": str(target_dir),
        "files": sorted(output_names),
        "credential_transfer": credential_status,
        "warnings": warnings,
    }
