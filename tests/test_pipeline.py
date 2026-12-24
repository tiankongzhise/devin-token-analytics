from __future__ import annotations

from datetime import date
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from devin_token_analytics.analysis_check import compare_analysis_values, run_analysis_check
from devin_token_analytics.analyze import (
    aggregate_events,
    analyze_database,
    build_period_comparisons,
    build_period_usage,
    build_rate_limit_recovery,
    build_scope_definitions,
    build_usage_quota_windows,
    summarize_accounts,
    summarize_device_accounts,
    summarize_devices,
    summarize_models,
)
from devin_token_analytics.analyze_fast import analyze_database_fast
from devin_token_analytics.config import PgSyncConfig, inject_dsn_credentials, resolve_pg_sync_config
from devin_token_analytics.db import (
    analysis_needs_rebuild,
    connect,
    enqueue_sync_rows,
    get_sync_meta,
    insert_missing_rows,
    insert_rows,
    mark_analysis_clean,
    mark_analysis_dirty,
    replace_import_data,
    rows as db_rows,
    set_sync_meta,
    TABLE_SCHEMAS,
    USAGE_EVENT_SCHEMA,
    RATE_LIMIT_EVENT_SCHEMA,
)
from devin_token_analytics.identity import (
    NO_ACCOUNT_KEY,
    annotate_fact_rows,
    build_identity_context,
    stable_event_key,
)
from devin_token_analytics.portable_bundle import (
    BASE_OUTPUT_FILENAMES,
    MANIFEST_FILENAME,
    TRANSFER_FILENAME,
    PortableBundleError,
    PortableBundleSources,
    create_portable_bundle,
    validate_portable_config,
)
from devin_token_analytics.pgsql_sync import (
    PG_TABLE_NAMES,
    PUSH_ORDER,
    PgSyncError,
    _connect_postgres,
    _insert_pulled_rows,
    _sqlite_columns,
    _upsert_pg_rows,
    get_sync_status,
    pg_schema_missing_objects,
    pg_schema_missing_runtime_privileges,
    pull_changes,
    push_pending,
    sanitize_sync_error,
    sync_once,
    validate_pg_schema,
)
from devin_token_analytics.extract import (
    attribute_episode_sessions,
    build_rate_limit_episodes,
    extract_limit_events_incremental,
    extract_rate_limit_events,
    extract_usage_events,
    extract_usage_quota_events,
    read_session_titles,
)
from devin_token_analytics.timeutil import local_day_start_epoch, parse_iso_utc
from devin_token_analytics.periods import reference_specs, shift_months_clamped
from devin_token_analytics import pricing as pricing_runtime
from devin_token_analytics.pricing import build_cost_analysis, cost_for_usage, lookup_rate_card
from devin_token_analytics.pricing_data import MODEL_RATES, RATE_SOURCES
from devin_token_analytics.pricing_snapshot import (
    GeneratedPricingSnapshot,
    PricingSnapshot,
    PricingSnapshotError,
    SWE_DISCOUNTED_RATES,
    SWE_DISCOUNT_NOTE,
    SWE_FLASH_STANDARD_RATES,
    SWE_FLASH_NOTE,
    diff_snapshots,
    embedded_pricing_snapshot,
    generate_pricing_snapshot,
    merge_rates,
    read_snapshot_json,
    validate_snapshot,
    write_snapshot_json,
)
from devin_token_analytics.report import write_markdown_report
from devin_token_analytics.webserver import (
    PORTABLE_BUNDLE_HEADER,
    PORTABLE_BUNDLE_HEADER_VALUE,
    PRICING_REFRESH_HEADER,
    PRICING_REFRESH_HEADER_VALUE,
    SHUTDOWN_HEADER,
    SHUTDOWN_HEADER_VALUE,
    VERIFY_ANALYSIS_HEADER,
    VERIFY_ANALYSIS_HEADER_VALUE,
    WEBUI_SERVICE_NAME,
    WebUIHTTPServer,
    _pricing_refresh_lock,
    _query_dashboard,
    activate_stored_pricing_snapshot,
    make_handler,
    pricing_override_path,
)


def assistant_message(request_id: str, output: int = 10, input_tokens: int = 20) -> str:
    return json.dumps(
        {
            "role": "assistant",
            "content": "not imported",
            "message_id": f"msg-{request_id}",
            "metadata": {
                "request_id": request_id,
                "generation_model": "swe-2-1-max",
                "finish_reason": "stop",
                "started_generation_at": "2026-11-27T12:00:00.000000000Z",
                "created_at": "2026-11-27T12:00:10.000000000Z",
                "metrics": {
                    "ttft_ms": 1000,
                    "total_time_ms": 10000,
                    "input_tokens": input_tokens,
                    "output_tokens": output,
                    "cache_read_tokens": 200,
                    "cache_creation_tokens": None,
                    "context_input_tokens": input_tokens + 200,
                    "tpot_ms": 1.0,
                    "tokens_per_sec": 2.0,
                },
            },
        }
    )


def pricing_snapshot_with_added_model(uid: str, generated_on: str = "2099-01-01") -> PricingSnapshot:
    base = embedded_pricing_snapshot()
    rates = dict(base.rates)
    sources = dict(base.sources)
    tiers = dict(base.tiers)
    rates[uid] = (1.0, 0.1, None, 2.0)
    sources[uid] = "cli-only"
    tiers[uid] = "Low cost"
    return PricingSnapshot(
        rates=rates,
        sources=sources,
        tiers=tiers,
        generated_on=generated_on,
        docs_table_date=base.docs_table_date,
        cli_rate_count=base.cli_rate_count,
        docs_rate_count=base.docs_rate_count,
    )


class PresentationOrderingTests(unittest.TestCase):
    def test_period_usage_presentations_are_newest_first(self) -> None:
        fixtures = {
            "daily": ("usage_daily", ["2026-11-28", "2026-11-29", "2026-11-30"]),
            "weekly": ("usage_weekly", ["2026-W46", "2026-W47", "2026-W48"]),
            "monthly": ("usage_monthly", ["2026-09", "2026-10", "2026-11"]),
        }
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                for table, keys in fixtures.values():
                    for index, key in enumerate(keys):
                        start_epoch = (index + 1) * 100
                        conn.execute(
                            f'INSERT INTO "{table}" (period_key, period_start_local, period_end_local, period_start_epoch, period_end_epoch, is_partial) VALUES (?,?,?,?,?,?)',
                            (key, key, key, start_epoch, start_epoch + 1, 0),
                        )
                payload = _query_dashboard(conn)
                report_path = Path(tmp) / "report.md"
                write_markdown_report(conn, report_path, {}, {})
                report_text = report_path.read_text(encoding="utf-8")
            finally:
                conn.close()

        for api_key, (_, keys) in fixtures.items():
            self.assertEqual(
                [row["period_key"] for row in payload[api_key]],
                list(reversed(keys)),
                f"{api_key} should be sorted newest-first",
            )

        report_sections = {
            "daily": ("### 按日", "### 按 ISO 周"),
            "weekly": ("### 按 ISO 周", "### 按月"),
            "monthly": ("### 按月", "## 8. 同环比分析"),
        }
        for api_key, (_, keys) in fixtures.items():
            start_heading, end_heading = report_sections[api_key]
            section = report_text.split(start_heading, 1)[1].split(end_heading, 1)[0]
            positions = [section.index(key) for key in reversed(keys)]
            self.assertEqual(positions, sorted(positions), f"report {api_key} should be sorted newest-first")


class LimitPosturePresentationTests(unittest.TestCase):
    def test_dashboard_and_report_headline_use_latest_episode(self) -> None:
        def episode_row(episode_id: str, epoch: int, local: str, reset_local: str) -> dict:
            return {
                "episode_id": episode_id,
                "account_key": "account-a",
                "device_ids": "device-a",
                "first_seen_utc": "u",
                "first_seen_epoch": epoch,
                "first_seen_local": local,
                "last_seen_utc": "u",
                "last_seen_epoch": epoch,
                "last_seen_local": local,
                "reset_at_utc": "u",
                "reset_at_epoch": epoch + 600,
                "reset_at_local": reset_local,
                "event_count": 2,
                "session_ids": "sess-a",
                "source_files": "f",
                "message": "m",
            }

        rows = [
            episode_row("ep-prev", 1000, "2026-12-23T20:00:00+08:00", "2026-12-23T20:15:00+08:00"),
            episode_row("ep-morning", 2000, "2026-12-24T10:22:34+08:00", "2026-12-24T10:24:00+08:00"),
            episode_row("ep-afternoon", 3000, "2026-12-24T14:44:44+08:00", "2026-12-24T15:01:00+08:00"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                insert_rows(conn, "rate_limit_episodes", rows)
                payload = _query_dashboard(conn)
                report_path = Path(tmp) / "report.md"
                write_markdown_report(conn, report_path, {}, {})
                report_text = report_path.read_text(encoding="utf-8")
            finally:
                conn.close()

        self.assertEqual(payload["rate_limit_episode"]["episode_id"], "ep-afternoon")
        self.assertEqual(payload["rate_limit_first_of_day_episode"]["episode_id"], "ep-morning")
        self.assertIn("最近命中限额（本地）", report_text)
        self.assertIn("2026-12-24T14:44:44+08:00", report_text)
        self.assertIn("当日首次命中", report_text)
        self.assertIn("2026-12-24T10:22:34+08:00", report_text)
        self.assertIn("2026-12-23T20:00:00+08:00", report_text)

    def test_single_episode_of_day_omits_first_of_day_line(self) -> None:
        row = {
            "episode_id": "ep-only",
            "account_key": "account-a",
            "device_ids": "device-a",
            "first_seen_utc": "u",
            "first_seen_epoch": 2000,
            "first_seen_local": "2026-12-24T10:22:34+08:00",
            "last_seen_utc": "u",
            "last_seen_epoch": 2000,
            "last_seen_local": "2026-12-24T10:22:34+08:00",
            "reset_at_utc": "u",
            "reset_at_epoch": 2600,
            "reset_at_local": "2026-12-24T10:24:00+08:00",
            "event_count": 1,
            "session_ids": "sess-a",
            "source_files": "f",
            "message": "m",
        }
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                insert_rows(conn, "rate_limit_episodes", [row])
                payload = _query_dashboard(conn)
                report_path = Path(tmp) / "report.md"
                write_markdown_report(conn, report_path, {}, {})
                report_text = report_path.read_text(encoding="utf-8")
            finally:
                conn.close()

        self.assertEqual(payload["rate_limit_episode"]["episode_id"], "ep-only")
        self.assertEqual(payload["rate_limit_first_of_day_episode"]["episode_id"], "ep-only")
        self.assertNotIn("当日首次命中（本地，限额日分析锚点）", report_text)


class PowerShellLauncherTests(unittest.TestCase):
    def test_hidden_launcher_and_shortcut_installer_scripts(self) -> None:
        start_script = (ROOT / "scripts" / "start-webui.ps1").read_text(encoding="utf-8-sig")
        installer_script = (ROOT / "scripts" / "install-webui-shortcut.ps1").read_text(encoding="utf-8-sig")

        self.assertIn("webui_service.py", start_script)
        self.assertIn("pythonw.exe", start_script)
        self.assertIn("--no-browser", start_script)
        self.assertIn("$process.WaitForExit()", start_script)
        self.assertNotIn("-Wait -PassThru", start_script)

        self.assertIn("[Environment]::GetFolderPath('Desktop')", installer_script)
        self.assertIn("WScript.Shell", installer_script)
        self.assertIn("-WindowStyle Hidden", installer_script)
        self.assertIn("-ExecutionPolicy Bypass", installer_script)
        self.assertIn("Devin Token WebUI.lnk", installer_script)
        self.assertIn("assets\\icon.ico", installer_script)
        self.assertIn("$shortcut.IconLocation = $IconLocation", installer_script)
        self.assertTrue((ROOT / "assets" / "icon.ico").is_file())
        self.assertFalse((ROOT / "start-webui-hidden.vbs").exists())

        portable_installer = (ROOT / "templates" / "portable" / "install-webui-shortcut-portable.ps1").read_text(
            encoding="utf-8-sig"
        )
        for script in (installer_script, portable_installer):
            self.assertIn("'Microsoft\\WindowsApps\\pwsh.exe'", script)
            self.assertIn("$PSHOME -like '*\\WindowsApps\\*'", script)
            self.assertIn("$env:LOCALAPPDATA", script)


class PortableBundleTests(unittest.TestCase):
    def make_sources(self, root: Path) -> PortableBundleSources:
        (root / "devin.exe").write_bytes(b"fake-devin-exe")
        (root / "pg.exe").write_bytes(b"fake-pg-exe")
        (root / "icon.ico").write_bytes(b"fake-icon")
        (root / "config.json").write_text(
            json.dumps(
                {
                    "pg_dsn": "postgresql://db.example.internal:5432/devin_token_analytics",
                    "pg_schema": "public",
                    "pg_password_credential": "devin-token-analytics/pgsql/devin_token_analytics/app",
                }
            ),
            encoding="utf-8",
        )
        return PortableBundleSources(
            devin_exe=root / "devin.exe",
            pg_cred_migrate_exe=root / "pg.exe",
            config_json=root / "config.json",
            icon_ico=root / "icon.ico",
            template_dir=ROOT / "templates" / "portable",
        )

    def test_create_portable_bundle_without_credentials_copies_only_generated_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = self.make_sources(root)
            output = root / "bundle-output"
            result = create_portable_bundle(str(output), include_credentials=False, sources=sources)

            self.assertTrue(result["ok"])
            self.assertEqual(result["credential_transfer"], "not_included")
            self.assertEqual(set(result["files"]), set(BASE_OUTPUT_FILENAMES))
            self.assertNotIn(TRANSFER_FILENAME, result["files"])
            self.assertFalse((output / "data").exists())
            self.assertFalse((output / "reports").exists())
            self.assertEqual((output / "config.json").read_bytes(), (root / "config.json").read_bytes())
            self.assertEqual((output / "devin-tokens.exe").read_bytes(), b"fake-devin-exe")
            self.assertEqual((output / "pg-cred-migrate.exe").read_bytes(), b"fake-pg-exe")

            manifest = json.loads((output / MANIFEST_FILENAME).read_text(encoding="utf-8"))
            self.assertEqual(manifest["format"], "devin-token-analytics-portable-bundle")
            self.assertEqual(manifest["credential_transfer"], "not_included")
            self.assertNotIn(str(output), json.dumps(manifest, ensure_ascii=False))
            self.assertEqual(set(manifest["files"]), set(BASE_OUTPUT_FILENAMES) - {MANIFEST_FILENAME})
            for name, entry in manifest["files"].items():
                self.assertEqual(entry["sha256"], hashlib.sha256((output / name).read_bytes()).hexdigest())

    def test_create_portable_bundle_requires_explicit_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = self.make_sources(root)
            output = root / "bundle-output"
            create_portable_bundle(str(output), include_credentials=False, sources=sources)
            with self.assertRaises(PortableBundleError):
                create_portable_bundle(str(output), include_credentials=False, sources=sources)
            result = create_portable_bundle(str(output), include_credentials=False, overwrite=True, sources=sources)
            self.assertTrue(result["ok"])

    def test_portable_config_rejects_embedded_credentials_without_leaking_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            secret = "plain-test-secret"
            config.write_text(json.dumps({"pg_dsn": "postgresql://" + "user:" + secret + "@db.example.internal/app"}), encoding="utf-8")
            with self.assertRaises(PortableBundleError) as raised:
                validate_portable_config(config)
            self.assertNotIn(secret, str(raised.exception))

            config.write_text(json.dumps({"pg_password": secret}), encoding="utf-8")
            with self.assertRaises(PortableBundleError):
                validate_portable_config(config)

    def test_credential_export_passes_passphrase_by_stdin_not_argv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = self.make_sources(root)
            output = root / "bundle-output"
            passphrase = "fixture-passphrase-123"
            calls = []

            def fake_run(command, **kwargs):
                calls.append((command, kwargs))
                transfer = Path(command[command.index("--output") + 1])
                transfer.write_text("encrypted fixture", encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

            with mock.patch("devin_token_analytics.portable_bundle.subprocess.run", side_effect=fake_run):
                result = create_portable_bundle(
                    str(output),
                    credential_passphrase=passphrase,
                    include_credentials=True,
                    sources=sources,
                )

            self.assertEqual(result["credential_transfer"], "created")
            self.assertTrue((output / TRANSFER_FILENAME).is_file())
            self.assertEqual(len(calls), 1)
            command, kwargs = calls[0]
            self.assertIn("--passphrase-stdin", command)
            self.assertNotIn(passphrase, command)
            self.assertEqual(kwargs["input"], passphrase.encode("utf-8") + b"\n")

    def test_credential_export_failure_leaves_no_partial_generated_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = self.make_sources(root)
            output = root / "bundle-output"

            def failed_run(command, **kwargs):
                return SimpleNamespace(returncode=2, stdout=b"", stderr=b"credential export failed")

            with mock.patch("devin_token_analytics.portable_bundle.subprocess.run", side_effect=failed_run):
                with self.assertRaises(PortableBundleError):
                    create_portable_bundle(
                        str(output),
                        credential_passphrase="fixture-passphrase-123",
                        include_credentials=True,
                        sources=sources,
                    )

            self.assertTrue(output.is_dir())
            self.assertEqual(list(output.iterdir()), [])
            self.assertEqual([p for p in root.iterdir() if p.name.startswith(".bundle-output.bundle-")], [])

    def test_portable_static_ui_and_templates_exist(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        styles_css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        self.assertIn('data-page="portable"', index_html)
        self.assertIn('id="portable-output"', index_html)
        self.assertIn('type="password"', index_html)
        self.assertIn("/api/portable-bundle", app_js)
        self.assertIn(PORTABLE_BUNDLE_HEADER, app_js)
        self.assertIn("credential_passphrase", app_js)
        self.assertIn(".portable-form", styles_css)
        for name in BASE_OUTPUT_FILENAMES:
            if name.endswith((".cmd", ".ps1", ".md")) and name != MANIFEST_FILENAME:
                self.assertTrue((ROOT / "templates" / "portable" / name).is_file(), name)


class WebServerPortableBundleTests(unittest.TestCase):
    def test_portable_bundle_endpoint_requires_confirmation_and_never_writes_during_auth_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sqlite_path = root / "analytics.db"
            conn = connect(sqlite_path)
            conn.close()
            web_root = root / "web"
            web_root.mkdir()
            (web_root / "index.html").write_text("<html></html>", encoding="utf-8")
            report_path = root / "report.md"
            report_path.write_text("# report", encoding="utf-8")
            handler = make_handler(root / "source.db", root / "logs", sqlite_path, report_path, web_root)
            server = WebUIHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, name="test-webui-portable", daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}"
            try:
                with mock.patch("devin_token_analytics.webserver.create_portable_bundle") as create_bundle:
                    create_bundle.return_value = {
                        "ok": True,
                        "output_dir": str(root / "out"),
                        "files": ["devin-tokens.exe"],
                        "credential_transfer": "created",
                        "warnings": [],
                    }
                    body = json.dumps(
                        {
                            "output_dir": str(root / "out"),
                            "include_credentials": True,
                            "credential_passphrase": "endpoint-passphrase-123",
                            "overwrite": False,
                        }
                    ).encode("utf-8")
                    unconfirmed = urllib.request.Request(
                        f"{url}/api/portable-bundle",
                        data=body,
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as raised:
                        urllib.request.urlopen(unconfirmed, timeout=3)
                    self.assertEqual(raised.exception.code, 403)
                    create_bundle.assert_not_called()

                    confirmed = urllib.request.Request(
                        f"{url}/api/portable-bundle",
                        data=body,
                        method="POST",
                        headers={
                            "Content-Type": "application/json",
                            PORTABLE_BUNDLE_HEADER: PORTABLE_BUNDLE_HEADER_VALUE,
                        },
                    )
                    with urllib.request.urlopen(confirmed, timeout=3) as response:
                        payload = json.loads(response.read().decode("utf-8"))
                    self.assertTrue(payload["ok"])
                    create_bundle.assert_called_once_with(
                        output_dir=str(root / "out"),
                        credential_passphrase="endpoint-passphrase-123",
                        include_credentials=True,
                        overwrite=False,
                    )

                    create_bundle.reset_mock()
                    malformed_body = json.dumps(
                        {
                            "output_dir": str(root / "out"),
                            "include_credentials": "false",
                            "credential_passphrase": "endpoint-passphrase-123",
                            "overwrite": False,
                        }
                    ).encode("utf-8")
                    malformed = urllib.request.Request(
                        f"{url}/api/portable-bundle",
                        data=malformed_body,
                        method="POST",
                        headers={
                            "Content-Type": "application/json",
                            PORTABLE_BUNDLE_HEADER: PORTABLE_BUNDLE_HEADER_VALUE,
                        },
                    )
                    with self.assertRaises(urllib.error.HTTPError) as raised:
                        urllib.request.urlopen(malformed, timeout=3)
                    self.assertEqual(raised.exception.code, 400)
                    create_bundle.assert_not_called()
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()


class WebServerAnalysisVerificationTests(unittest.TestCase):
    def test_static_ui_contains_analysis_verification_control(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="verify-analysis"', index_html)
        self.assertIn("校对", index_html)
        self.assertIn("/api/verify-analysis", app_js)
        self.assertIn(VERIFY_ANALYSIS_HEADER, app_js)
        self.assertIn("一致通过", app_js)
        self.assertIn("不一致异常", app_js)

    def test_verify_analysis_endpoint_returns_consistency_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sqlite_path = root / "analytics.db"
            conn = connect(sqlite_path)
            conn.close()
            web_root = root / "web"
            web_root.mkdir()
            (web_root / "index.html").write_text("<html></html>", encoding="utf-8")
            report_path = root / "report.md"
            report_path.write_text("# report", encoding="utf-8")
            handler = make_handler(root / "source.db", root / "logs", sqlite_path, report_path, web_root)
            server = WebUIHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, name="test-webui-verify", daemon=True)
            thread.start()
            try:
                unconfirmed = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/verify-analysis",
                    data=b"",
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    urllib.request.urlopen(unconfirmed, timeout=3)
                self.assertEqual(raised.exception.code, 403)

                request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/verify-analysis",
                    data=b"",
                    method="POST",
                    headers={VERIFY_ANALYSIS_HEADER: VERIFY_ANALYSIS_HEADER_VALUE},
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["consistent"])
        self.assertEqual(payload["status"], "pass")
        self.assertEqual(payload["message"], "一致通过")
        self.assertEqual(payload["mismatch_count"], 0)
        self.assertIn("python_reference", payload["duration_ms"])
        self.assertIn("optimized", payload["duration_ms"])


class WebServerPricingRefreshTests(unittest.TestCase):
    def test_static_ui_contains_pricing_refresh_control(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        styles_css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        self.assertIn('id="refresh-pricing"', index_html)
        self.assertIn("更新模型定价", index_html)
        self.assertIn('id="pricing-refresh-result"', index_html)
        self.assertIn("/api/refresh-pricing", app_js)
        self.assertIn(PRICING_REFRESH_HEADER, app_js)
        self.assertIn("老模型核对", app_js)
        self.assertIn(".pricing-refresh-result", styles_css)

    def test_refresh_pricing_endpoint_requires_confirmation_activates_snapshot_and_returns_audit(self) -> None:
        self.addCleanup(pricing_runtime.activate_embedded_pricing_snapshot)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sqlite_path = root / "analytics.db"
            conn = connect(sqlite_path)
            conn.close()
            web_root = root / "web"
            web_root.mkdir()
            (web_root / "index.html").write_text("<html></html>", encoding="utf-8")
            report_path = root / "report.md"
            report_path.write_text("# report", encoding="utf-8")
            handler = make_handler(root / "source.db", root / "logs", sqlite_path, report_path, web_root)
            server = WebUIHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, name="test-webui-pricing-refresh", daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}"
            try:
                refreshed = pricing_snapshot_with_added_model("test-pricing-refresh-model")
                generation = GeneratedPricingSnapshot(
                    snapshot=refreshed,
                    module_output_path=ROOT / "src" / "devin_token_analytics" / "pricing_data.py",
                    module_written=True,
                    runtime_override_path=pricing_override_path(sqlite_path),
                    runtime_override_written=True,
                )
                with mock.patch("devin_token_analytics.webserver.generate_pricing_snapshot", return_value=generation) as generate:
                    unconfirmed = urllib.request.Request(
                        f"{url}/api/refresh-pricing",
                        data=b"",
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as raised:
                        urllib.request.urlopen(unconfirmed, timeout=3)
                    self.assertEqual(raised.exception.code, 403)
                    generate.assert_not_called()

                    confirmed = urllib.request.Request(
                        f"{url}/api/refresh-pricing",
                        data=b"",
                        method="POST",
                        headers={PRICING_REFRESH_HEADER: PRICING_REFRESH_HEADER_VALUE},
                    )
                    with urllib.request.urlopen(confirmed, timeout=5) as response:
                        payload = json.loads(response.read().decode("utf-8"))

                    generate.assert_called_once_with(
                        module_output_path=ROOT / "src" / "devin_token_analytics" / "pricing_data.py",
                        runtime_override_path=pricing_override_path(sqlite_path),
                        module_required=False,
                    )

                    with mock.patch("devin_token_analytics.webserver._is_loopback_client", return_value=False):
                        remote = urllib.request.Request(
                            f"{url}/api/refresh-pricing",
                            data=b"",
                            method="POST",
                            headers={PRICING_REFRESH_HEADER: PRICING_REFRESH_HEADER_VALUE},
                        )
                        with self.assertRaises(urllib.error.HTTPError) as raised_remote:
                            urllib.request.urlopen(remote, timeout=3)
                        self.assertEqual(raised_remote.exception.code, 403)
                    self.assertEqual(generate.call_count, 1)

                    self.assertTrue(_pricing_refresh_lock.acquire(blocking=False))
                    try:
                        concurrent = urllib.request.Request(
                            f"{url}/api/refresh-pricing",
                            data=b"",
                            method="POST",
                            headers={PRICING_REFRESH_HEADER: PRICING_REFRESH_HEADER_VALUE},
                        )
                        with self.assertRaises(urllib.error.HTTPError) as raised_busy:
                            urllib.request.urlopen(concurrent, timeout=3)
                        self.assertEqual(raised_busy.exception.code, 409)
                    finally:
                        _pricing_refresh_lock.release()
                    self.assertEqual(generate.call_count, 1)

                    generate.side_effect = PricingSnapshotError("official pricing source unavailable")
                    failing = urllib.request.Request(
                        f"{url}/api/refresh-pricing",
                        data=b"",
                        method="POST",
                        headers={PRICING_REFRESH_HEADER: PRICING_REFRESH_HEADER_VALUE},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as raised_failure:
                        urllib.request.urlopen(failing, timeout=3)
                    self.assertEqual(raised_failure.exception.code, 502)
                    self.assertIn("official pricing source unavailable", raised_failure.exception.read().decode("utf-8"))
                    self.assertEqual(pricing_runtime.current_pricing_view().generated_on, "2099-01-01")
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["generated_on"], "2099-01-01")
        self.assertEqual(payload["audit"]["added_count"], 1)
        self.assertEqual(payload["audit"]["added_models"][0]["model_uid"], "test-pricing-refresh-model")
        self.assertEqual(pricing_runtime.current_pricing_view().kind, "runtime-override")
        self.assertIsNotNone(lookup_rate_card("test-pricing-refresh-model"))

    def test_startup_activation_loads_valid_runtime_override(self) -> None:
        self.addCleanup(pricing_runtime.activate_embedded_pricing_snapshot)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sqlite_path = root / "analytics.db"
            snapshot = pricing_snapshot_with_added_model("test-startup-override-model")
            write_snapshot_json(snapshot, pricing_override_path(sqlite_path))

            activation = activate_stored_pricing_snapshot(sqlite_path)

            self.assertEqual(activation["active"], "runtime-override")
            self.assertEqual(pricing_runtime.current_pricing_view().kind, "runtime-override")
            self.assertIsNotNone(lookup_rate_card("test-startup-override-model"))

    def test_startup_activation_ignores_override_older_than_embedded_baseline(self) -> None:
        self.addCleanup(pricing_runtime.activate_embedded_pricing_snapshot)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sqlite_path = root / "analytics.db"
            snapshot = pricing_snapshot_with_added_model("test-stale-override-model", generated_on="2000-01-01")
            write_snapshot_json(snapshot, pricing_override_path(sqlite_path))

            activation = activate_stored_pricing_snapshot(sqlite_path)

            self.assertEqual(activation["active"], "embedded-newer")
            self.assertEqual(pricing_runtime.current_pricing_view().kind, "embedded")
            self.assertIsNone(lookup_rate_card("test-stale-override-model"))


class WebServerShutdownTests(unittest.TestCase):
    def test_static_ui_contains_shutdown_control(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="shutdown"', index_html)
        self.assertIn("关闭服务", index_html)
        self.assertIn("/api/shutdown", app_js)
        self.assertIn(SHUTDOWN_HEADER, app_js)
        self.assertIn("shutdownService", app_js)

    def test_shutdown_endpoint_requires_confirmation_and_stops_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sqlite_path = root / "analytics.db"
            conn = connect(sqlite_path)
            conn.close()
            web_root = root / "web"
            web_root.mkdir()
            (web_root / "index.html").write_text("<html></html>", encoding="utf-8")
            report_path = root / "report.md"
            report_path.write_text("# report", encoding="utf-8")
            handler = make_handler(root / "source.db", root / "logs", sqlite_path, report_path, web_root)
            server = WebUIHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, name="test-webui", daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}"
            try:
                with urllib.request.urlopen(f"{url}/api/server-info", timeout=3) as response:
                    info = json.loads(response.read().decode("utf-8"))
                self.assertEqual(info["service"], WEBUI_SERVICE_NAME)
                self.assertEqual(info["port"], server.server_port)

                service_spec = importlib.util.spec_from_file_location("webui_service", ROOT / "scripts" / "webui_service.py")
                self.assertIsNotNone(service_spec)
                self.assertIsNotNone(service_spec.loader)
                service = importlib.util.module_from_spec(service_spec)
                service_spec.loader.exec_module(service)
                probe_state, probe_payload = service.probe_server("127.0.0.1", server.server_port)
                self.assertEqual(probe_state, "running")
                self.assertEqual(probe_payload["service"], WEBUI_SERVICE_NAME)

                unconfirmed = urllib.request.Request(f"{url}/api/shutdown", data=b"{}", method="POST")
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    urllib.request.urlopen(unconfirmed, timeout=3)
                self.assertEqual(raised.exception.code, 403)
                self.assertTrue(thread.is_alive())

                confirmed = urllib.request.Request(
                    f"{url}/api/shutdown",
                    data=b"{}",
                    method="POST",
                    headers={SHUTDOWN_HEADER: SHUTDOWN_HEADER_VALUE},
                )
                with urllib.request.urlopen(confirmed, timeout=3) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                self.assertTrue(payload["ok"])
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
            finally:
                if thread.is_alive():
                    server.shutdown()
                    thread.join(timeout=3)
                server.server_close()


class WebServerSessionTitleTests(unittest.TestCase):
    def test_static_ui_uses_user_visible_session_title(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        styles_css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        self.assertIn("标题实时读取不落盘", index_html)
        self.assertIn("sessionDisplayCell", app_js)
        self.assertIn("session_title", app_js)
        self.assertIn("session 标题", app_js)
        self.assertIn(".session-cell", styles_css)

    def test_dashboard_annotates_loopback_titles_without_replacing_session_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_path = root / "source.db"
            source = sqlite3.connect(source_path)
            source.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, working_directory TEXT NOT NULL, model TEXT NOT NULL, title TEXT)")
            source.execute("INSERT INTO sessions VALUES ('session-a', 'E:\\github\\project-a', '', 'Synthetic session title')")
            source.commit()
            source.close()

            sqlite_path = root / "analytics.db"
            conn = connect(sqlite_path)
            try:
                with conn:
                    conn.execute(
                        "INSERT INTO summary_session (scope, session_id, project_name, working_directory, models, total_tokens, generations) VALUES (?,?,?,?,?,?,?)",
                        ("current_day_all", "session-a", "project-a", "E:\\github\\project-a", "swe-2-1-max", 100, 1),
                    )
                    conn.execute(
                        "INSERT INTO summary_session (scope, session_id, project_name, working_directory, models, total_tokens, generations) VALUES (?,?,?,?,?,?,?)",
                        ("current_day_all", "session-b", "project-a", "E:\\github\\project-a", "swe-2-1-max", 50, 1),
                    )
            finally:
                conn.close()

            web_root = root / "web"
            web_root.mkdir()
            (web_root / "index.html").write_text("<html></html>", encoding="utf-8")
            report_path = root / "report.md"
            report_path.write_text("# report", encoding="utf-8")
            handler = make_handler(source_path, root / "logs", sqlite_path, report_path, web_root)
            server = WebUIHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, name="test-webui-titles", daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/api/dashboard"
                with urllib.request.urlopen(url, timeout=3) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                rows = {row["session_id"]: row for row in payload["sessions"]}
                self.assertEqual(rows["session-a"]["session_title"], "Synthetic session title")
                self.assertEqual(rows["session-a"]["session_id"], "session-a")
                self.assertIsNone(rows["session-b"]["session_title"])
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()


class ExtractionTests(unittest.TestCase):
    def make_source_db(self, path: Path) -> None:
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, working_directory TEXT NOT NULL, model TEXT NOT NULL, title TEXT)"
        )
        conn.execute(
            "CREATE TABLE message_nodes (row_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, node_id INTEGER NOT NULL, created_at INTEGER NOT NULL, chat_message TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO sessions VALUES ('session-a', 'E:\\github\\project-a', '', 'Synthetic session title')"
        )
        # The same request is persisted twice in Devin conversation trees.
        conn.execute(
            "INSERT INTO message_nodes VALUES (1, 'session-a', 1, 1795783200, ?)",
            (assistant_message("req-a", output=10, input_tokens=20),),
        )
        conn.execute(
            "INSERT INTO message_nodes VALUES (2, 'session-a', 2, 1795783201, ?)",
            (assistant_message("req-a", output=10, input_tokens=20),),
        )
        conn.execute(
            "INSERT INTO message_nodes VALUES (3, 'session-a', 3, 1795783202, ?)",
            (assistant_message("req-b", output=5, input_tokens=30),),
        )
        conn.commit()
        conn.close()

    def test_usage_extraction_deduplicates_request_id_and_preserves_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "sessions.db"
            self.make_source_db(db_path)
            events, stats = extract_usage_events(db_path)
            titles = read_session_titles(db_path)

        self.assertEqual(len(events), 2)
        self.assertEqual(stats["assistant_metric_rows"], 3)
        self.assertEqual(stats["duplicate_rows_removed"], 1)
        first = next(row for row in events if row["request_id"] == "req-a")
        self.assertEqual(first["rows_seen"], 2)
        self.assertEqual(first["project_name"], "project-a")
        self.assertNotIn("session_title", first)
        self.assertEqual(titles, {"session-a": "Synthetic session title"})
        self.assertEqual(first["input_tokens"], 20)
        self.assertEqual(first["cache_read_tokens"], 200)
        self.assertEqual(first["cache_creation_tokens"], 0)
        self.assertEqual(first["cache_creation_reported"], 0)
        self.assertEqual(first["context_input_tokens"], 220)
        self.assertEqual(first["total_tokens"], 230)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "sessions.db"
            self.make_source_db(db_path)
            incremental, _ = extract_usage_events(db_path, since_row_id=2)
            cutoff = max(row["finished_at_epoch"] for row in events)
            cutoff_rows, _ = extract_usage_events(db_path, cutoff_epoch=cutoff)
        self.assertEqual([row["request_id"] for row in incremental], ["req-b"])
        self.assertEqual(cutoff_rows, [])

    def test_rate_limit_extraction_reads_timestamp_reset_and_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            log = log_dir / "devin-test.log"
            log.write_text(
                "2026-11-27T12:19:24.397937Z  WARN affogato::agent::control_loop: attempt=1 max=3 "
                "error=Inference(ServerError(message=Reached free model rate limit. Upgrade to Max for higher limits, "
                "or switch to a different model. Your limit will reset in 1 hour 40 minutes (at 14:01 UTC).)) "
                "Transient inference error; retrying on next iteration\n"
                "2026-11-27T12:19:24.398545Z  INFO session_db_call:session_db_job: chisel_agent::session_db: "
                "Saved 0 message nodes for session alive-chicory\n",
                encoding="utf-8",
            )
            events = extract_rate_limit_events(log_dir)

        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["session_id"], "alive-chicory")
        self.assertEqual(event["timestamp_utc"], "2026-11-27T12:19:24.397Z")
        self.assertEqual(event["reset_at_utc"], "2026-11-27T14:01:00.000Z")
        self.assertEqual(event["event_type"], "retry_warning")

    def test_rate_limit_extraction_recognizes_acp_free_model_limit_form(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            log = log_dir / "devin-newform.log"
            log.write_text(
                "2026-12-24T02:22:34.168828Z  INFO session_db_call:session_db_job: chisel_agent::session_db: "
                "Saved 0 message nodes for session berry-mantis\n"
                "2026-12-24T02:22:34.172584Z  WARN chisel_core::translator: ACP: agent error (FreeModelLimit): "
                "Reached free model rate limit. Upgrade to Max for higher limits, or switch to a different model. "
                "Your limit will reset in 26 seconds (at 02:24 UTC).\n",
                encoding="utf-8",
            )
            events = extract_rate_limit_events(log_dir)

        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["event_type"], "acp_free_model_limit")
        self.assertEqual(event["session_id"], "berry-mantis")
        self.assertEqual(event["reset_at_utc"], "2026-12-24T02:24:00.000Z")
        self.assertEqual(
            event["message"],
            "Reached free model rate limit. Upgrade to Max for higher limits, or switch to a different model. "
            "Your limit will reset in 26 seconds (at 02:24 UTC).",
        )

    def test_rate_limit_extraction_ignores_toolbox_exec_session_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            log = log_dir / "devin-exec-pollution.log"
            log.write_text(
                "2026-12-24T02:22:33.343885Z  INFO toolbox::tools::exec::session_manager: "
                "session_id=baseline-tests [create_session] creating RawExec session\n"
                "2026-12-24T02:22:34.172584Z  WARN chisel_core::translator: ACP: agent error (FreeModelLimit): "
                "Reached free model rate limit. Upgrade to Max for higher limits, or switch to a different model. "
                "Your limit will reset in 26 seconds (at 02:24 UTC).\n",
                encoding="utf-8",
            )
            events = extract_rate_limit_events(log_dir)

        self.assertEqual(len(events), 1)
        self.assertIsNone(events[0]["session_id"])

    def test_rate_limit_reset_same_minute_does_not_roll_a_full_day(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            log = log_dir / "devin-reset-race.log"
            log.write_text(
                "2026-12-24T02:24:00.500000Z  WARN chisel_core::translator: ACP: agent error (FreeModelLimit): "
                "Reached free model rate limit. Upgrade to Max for higher limits, or switch to a different model. "
                "Your limit will reset in 30 seconds (at 02:24 UTC).\n",
                encoding="utf-8",
            )
            events = extract_rate_limit_events(log_dir)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["reset_at_utc"], "2026-12-24T02:24:00.000Z")

    def test_rate_limit_reset_rolls_to_next_day_when_minute_clearly_past(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            log = log_dir / "devin-reset-nextday.log"
            log.write_text(
                "2026-12-24T23:50:00.000000Z  WARN chisel_core::translator: ACP: agent error (FreeModelLimit): "
                "Reached free model rate limit. Upgrade to Max for higher limits, or switch to a different model. "
                "Your limit will reset in 20 minutes (at 00:10 UTC).\n",
                encoding="utf-8",
            )
            events = extract_rate_limit_events(log_dir)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["reset_at_utc"], "2026-12-25T00:10:00.000Z")

    def test_attribute_episode_sessions_uses_free_model_activity_evidence(self) -> None:
        hit_epoch = 1_000_000
        episodes = [
            {
                "episode_id": "ep-1",
                "account_key": "account-a",
                "device_ids": "device-a",
                "first_seen_epoch": hit_epoch,
                "session_ids": "noise-session",
            }
        ]
        usage_rows = [
            {
                "session_id": "active-free",
                "device_id": "device-a",
                "account_key": "account-a",
                "generation_model": "swe-2-1-max",
                "finished_at_epoch": hit_epoch - 60,
                "total_time_ms": 10_000,
            },
            {
                "session_id": "paid-session",
                "device_id": "device-a",
                "account_key": "account-a",
                "generation_model": "claude-sonnet-4-5",
                "finished_at_epoch": hit_epoch - 30,
                "total_time_ms": 10_000,
            },
            {
                "session_id": "idle-session",
                "device_id": "device-a",
                "account_key": "account-a",
                "generation_model": "swe-2-1-max",
                "finished_at_epoch": hit_epoch - 3_600,
                "total_time_ms": 10_000,
            },
            {
                "session_id": "other-device",
                "device_id": "device-b",
                "account_key": "account-a",
                "generation_model": "swe-2-1-max",
                "finished_at_epoch": hit_epoch - 30,
                "total_time_ms": 10_000,
            },
            {
                "session_id": "spanning-session",
                "device_id": "device-a",
                "account_key": "account-a",
                "generation_model": "swe-2-1-max",
                "finished_at_epoch": hit_epoch + 400,
                "total_time_ms": 500_000,
            },
        ]
        enriched = attribute_episode_sessions(episodes, usage_rows)
        self.assertEqual(enriched[0]["session_ids"], "active-free,spanning-session")

    def test_attribute_episode_sessions_keeps_log_evidence_without_usage_activity(self) -> None:
        episodes = [
            {
                "episode_id": "ep-1",
                "account_key": "account-a",
                "device_ids": "device-a",
                "first_seen_epoch": 1_000_000,
                "session_ids": "log-derived",
            }
        ]
        enriched = attribute_episode_sessions(episodes, [])
        self.assertEqual(enriched[0]["session_ids"], "log-derived")


    def test_usage_quota_extraction_reads_period_and_nearby_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            (log_dir / "devin-quota.log").write_text(
                "2026-11-19T04:40:41.581583Z  INFO session_db_call:session_db_job: chisel_agent::session_db: "
                "Saved 0 message nodes for session volcano-lungfish\n"
                "2026-11-19T04:40:41.582633Z  WARN chisel_core::translator: ACP: agent error (ResourceExhausted): "
                "Your weekly usage quota has been exhausted. Visit https://app.devin.ai/settings/usage to purchase on-demand usage or turn on auto-reload.\n",
                encoding="utf-8",
            )
            events = extract_usage_quota_events(log_dir)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["quota_period"], "weekly")
        self.assertEqual(events[0]["session_id"], "volcano-lungfish")
        self.assertEqual(events[0]["event_type"], "acp_error")

    def test_incremental_log_scan_skips_unchanged_files_and_keeps_overlap_keys_stable(self) -> None:
        rate_line = (
            "2026-11-27T12:19:24.397937Z  WARN affogato::agent::control_loop: "
            "error=Inference(ServerError(message=Reached free model rate limit. Your limit will reset in 1 hour (at 14:01 UTC).)) "
            "Transient inference error; retrying on next iteration\n"
        )
        session_line = (
            "2026-11-27T12:19:24.398545Z  INFO session_db_call:session_db_job: chisel_agent::session_db: "
            "Saved 0 message nodes for session alive-chicory\n"
        )
        quota_line = (
            "2026-11-27T12:20:01.000000Z  WARN chisel_core::translator: ACP: agent error (ResourceExhausted): "
            "Your weekly usage quota has been exhausted. Visit https://app.devin.ai/settings/usage to purchase on-demand usage or turn on auto-reload.\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            log = log_dir / "devin-incremental.log"
            log.write_text(rate_line + session_line, encoding="utf-8")

            initial_free, initial_quota, state, stats = extract_limit_events_incremental(log_dir)
            unchanged_free, unchanged_quota, state, unchanged_stats = extract_limit_events_incremental(
                log_dir,
                previous_state=state,
            )
            with log.open("a", encoding="utf-8") as handle:
                handle.write(quota_line)
            appended_free, appended_quota, state, appended_stats = extract_limit_events_incremental(
                log_dir,
                previous_state=state,
            )
            final_free, final_quota, _state, final_stats = extract_limit_events_incremental(
                log_dir,
                previous_state=state,
            )

        self.assertEqual(len(initial_free), 1)
        self.assertEqual(initial_quota, [])
        self.assertEqual(stats["log_files_scanned"], 1)
        self.assertEqual(unchanged_free, [])
        self.assertEqual(unchanged_quota, [])
        self.assertEqual(unchanged_stats["log_files_skipped"], 1)
        self.assertEqual(unchanged_stats["log_lines_scanned"], 0)
        self.assertEqual({row["event_key"] for row in appended_free}, {initial_free[0]["event_key"]})
        self.assertEqual(len(appended_quota), 1)
        self.assertGreater(appended_stats["log_lines_scanned"], 0)
        self.assertEqual(final_free, [])
        self.assertEqual(final_quota, [])
        self.assertEqual(final_stats["log_files_skipped"], 1)


class AnalysisTests(unittest.TestCase):
    def test_aggregate_events_uses_documented_token_accounting(self) -> None:
        events = [
            {
                "session_id": "s1",
                "project_name": "p1",
                "finished_at_epoch": 100,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 90,
                "cache_creation_tokens": 0,
                "context_input_tokens": 100,
                "total_tokens": 105,
                "total_time_ms": 10_000,
                "ttft_ms": 1_000,
                "input_reported": 1,
                "output_reported": 1,
                "cache_read_reported": 1,
                "cache_creation_reported": 0,
                "context_input_reported": 1,
            }
        ]
        result = aggregate_events(events)
        self.assertEqual(result["generations"], 1)
        self.assertEqual(result["total_tokens"], 105)
        self.assertAlmostEqual(result["cache_read_share"], 0.9)
        self.assertAlmostEqual(result["avg_output_tps"], 0.5)
        self.assertEqual(result["cache_creation_reported_generations"], 0)

    def test_fast_analysis_matches_reference_analysis_and_checker_passes(self) -> None:
        def usage_event(request: str, epoch: int, model: str, project: str, row_id: int) -> dict:
            row = {}
            for name, sql_type in USAGE_EVENT_SCHEMA:
                if sql_type.startswith("INTEGER"):
                    row[name] = 0
                elif sql_type.startswith("REAL"):
                    row[name] = None
                else:
                    row[name] = ""
            row.update({
                "event_key": stable_event_key("usage", "device-a", request),
                "device_id": "device-a",
                "account_key": "account-a",
                "account_attribution": "test",
                "request_id": request,
                "message_id": f"message-{request}",
                "session_id": f"session-{request}",
                "project_name": project,
                "working_directory": f"E:\\github\\{project}",
                "session_model": model,
                "generation_model": model,
                "finish_reason": "stop",
                "finished_at_epoch": epoch,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 20,
                "cache_creation_tokens": 0 if model.startswith("swe-") else 2,
                "context_input_tokens": 30 if model.startswith("swe-") else 32,
                "total_tokens": 35 if model.startswith("swe-") else 37,
                "input_reported": 1,
                "output_reported": 1,
                "cache_read_reported": 1,
                "cache_creation_reported": 0 if model.startswith("swe-") else 1,
                "context_input_reported": 1,
                "ttft_ms": 500.0,
                "total_time_ms": 5000.0,
                "rows_seen": 1,
                "first_row_id": row_id,
                "first_node_id": row_id,
            })
            return row

        def table_row(table: str, values: dict) -> dict:
            row = {}
            for name, sql_type in TABLE_SCHEMAS[table]:
                if name == "id":
                    continue
                if sql_type.startswith("INTEGER"):
                    row[name] = 0
                elif sql_type.startswith("REAL"):
                    row[name] = None
                else:
                    row[name] = ""
            row.update(values)
            return row

        day_start = local_day_start_epoch(date(2026, 11, 28))
        events = [
            usage_event("req-free-a", day_start + 3600, "swe-2-1-max", "project-a", 1),
            usage_event("req-free-b", day_start + 3660, "swe-2-flash", "project-a", 2),
            usage_event("req-recovery", day_start + 4500, "swe-2-1-max", "project-a", 4),
            usage_event("req-paid", day_start + 7200, "claude-opus-5-5-high", "project-b", 3),
        ]
        first_hit = day_start + 4000
        first_reset = day_start + 4300
        second_hit = day_start + 5000
        rate_episodes = [
            table_row("rate_limit_episodes", {
                "episode_id": "rate-ep-1",
                "account_key": "account-a",
                "first_seen_epoch": first_hit,
                "last_seen_epoch": first_hit,
                "reset_at_epoch": first_reset,
                "event_count": 1,
                "message": "rate limit 1",
            }),
            table_row("rate_limit_episodes", {
                "episode_id": "rate-ep-2",
                "account_key": "account-a",
                "first_seen_epoch": second_hit,
                "last_seen_epoch": second_hit,
                "reset_at_epoch": day_start + 5300,
                "event_count": 1,
                "message": "rate limit 2",
            }),
        ]
        usage_quota_episodes = [
            table_row("usage_quota_episodes", {
                "episode_id": "quota-ep-1",
                "account_key": "account-a",
                "quota_period": "weekly",
                "first_seen_epoch": day_start + 7300,
                "last_seen_epoch": day_start + 7300,
                "event_count": 1,
                "message": "quota",
            })
        ]
        reference_epoch = day_start + 12 * 3600
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                with conn:
                    insert_rows(conn, "usage_events", events)
                    insert_rows(conn, "rate_limit_episodes", rate_episodes)
                    insert_rows(conn, "usage_quota_episodes", usage_quota_episodes)
                    insert_rows(conn, "devices", [{
                        "device_id": "device-a",
                        "device_label": "Device A",
                        "hostname": "host-a",
                        "first_seen_at_utc": "u",
                        "last_seen_at_utc": "u",
                    }])
                    insert_rows(conn, "accounts", [{
                        "account_key": "account-a",
                        "user_id": "user-a",
                        "team_account_id": "team-a",
                        "org_id": "org-a",
                        "account_label": "Account A",
                        "first_seen_at_utc": "u",
                        "last_seen_at_utc": "u",
                    }])
                reference_tables, reference_context = analyze_database(conn, reference_epoch=reference_epoch)
                fast_tables, fast_context = analyze_database_fast(conn, reference_epoch=reference_epoch)
                counter = {"count": 0}
                mismatches = compare_analysis_values(
                    {"tables": reference_tables, "context": reference_context},
                    {"tables": fast_tables, "context": fast_context},
                    counter=counter,
                )
                check = run_analysis_check(conn)
            finally:
                conn.close()
        self.assertEqual(counter["count"], 0, mismatches[:3])
        self.assertTrue(check["consistent"], check["mismatches"][:3])
        self.assertEqual(check["message"], "一致通过")

    def test_daily_periods_are_zero_filled_and_compare_with_previous_day(self) -> None:
        events = [
            {
                "session_id": "s1",
                "project_name": "p1",
                "finished_at_epoch": 1795828800,  # 2026-11-28 12:00 local in UTC+8 test host
                "input_tokens": 1,
                "output_tokens": 1,
                "cache_read_tokens": 0,
                "cache_creation_tokens": 0,
                "context_input_tokens": 1,
                "total_tokens": 2,
                "total_time_ms": 1000,
            },
            {
                "session_id": "s1",
                "project_name": "p1",
                "finished_at_epoch": 1796001600,  # 2026-11-30 12:00 local in UTC+8 test host
                "input_tokens": 2,
                "output_tokens": 2,
                "cache_read_tokens": 0,
                "cache_creation_tokens": 0,
                "context_input_tokens": 2,
                "total_tokens": 4,
                "total_time_ms": 1000,
            },
        ]
        daily = build_period_usage(events, "daily")
        self.assertEqual(len(daily), 3)
        self.assertEqual(daily[1]["total_tokens"], 0)
        comparisons = build_period_comparisons(daily, [], [])
        last = next(row for row in comparisons if row["period_key"] == daily[-1]["period_key"])
        self.assertEqual(last["prev_total_tokens"], 0)
        self.assertIsNone(last["prev_change_pct"])

    def test_current_day_model_distribution_is_not_anchored_to_limit_day(self) -> None:
        current_day = date(2026, 11, 28)
        limit_day = date(2026, 11, 27)
        current_start = local_day_start_epoch(current_day)
        limit_epoch = local_day_start_epoch(limit_day) + 20 * 3600
        reference_epoch = current_start + 12 * 3600

        def event(epoch: int, model: str, total: int) -> dict:
            return {
                "session_id": f"session-{model}",
                "project_name": "p1",
                "generation_model": model,
                "finished_at_epoch": epoch,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": total,
                "cache_creation_tokens": 0,
                "context_input_tokens": total,
                "total_tokens": total,
                "total_time_ms": 1000,
            }

        events = [
            event(limit_epoch - 3600, "swe-2-1-max", 100),
            event(current_start + 3600, "claude-opus-5-5-high", 200),
            event(current_start + 7200, "swe-2-1-max", 300),
        ]
        episodes = [{"episode_id": "ep1", "first_seen_epoch": limit_epoch}]
        scopes, context = build_scope_definitions(events, episodes, reference_epoch=reference_epoch)
        rows = summarize_models(events, scopes)

        current_scope = next(row for row in scopes if row["scope"] == "current_day_all")
        self.assertEqual(current_scope["start_epoch"], current_start)
        self.assertEqual(current_scope["end_epoch"], local_day_start_epoch(date(2026, 11, 29)))
        self.assertEqual(context["current_day"], "2026-11-28")
        self.assertEqual(
            {row["generation_model"] for row in rows if row["scope"] == "current_day_all"},
            {"claude-opus-5-5-high", "swe-2-1-max"},
        )
        self.assertEqual(
            {row["generation_model"] for row in rows if row["scope"] == "trailing_24h_to_limit_all"},
            {"swe-2-1-max"},
        )


    def test_usage_quota_windows_include_paid_models_only(self) -> None:
        def event(epoch: int, model: str, total: int) -> dict:
            return {
                "session_id": "s1",
                "project_name": "p1",
                "generation_model": model,
                "finished_at_epoch": epoch,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": total,
                "cache_creation_tokens": 0,
                "context_input_tokens": total,
                "total_tokens": total,
                "total_time_ms": 1000,
            }

        episodes = [{
            "episode_id": "quota-ep",
            "quota_period": "weekly",
            "first_seen_epoch": 800000,
            "first_seen_utc": "u",
            "first_seen_local": "l",
        }]
        rows = build_usage_quota_windows(
            [event(799900, "claude-opus-5-5-high", 100), event(799901, "swe-2-1-max", 500)],
            episodes,
        )
        rolling = next(row for row in rows if row["window_type"] == "rolling_7d")
        self.assertEqual(rolling["generations"], 1)
        self.assertEqual(rolling["total_tokens"], 100)

    def test_rate_limit_recovery_estimates_post_reset_burn_rate(self) -> None:
        episodes = [
            {
                "episode_id": "ep1",
                "first_seen_epoch": 1000,
                "first_seen_utc": "u1",
                "first_seen_local": "l1",
                "reset_at_epoch": 2000,
                "reset_at_utc": "r1",
                "reset_at_local": "rl1",
            },
            {
                "episode_id": "ep2",
                "first_seen_epoch": 3200,
                "first_seen_utc": "u2",
                "first_seen_local": "l2",
                "reset_at_epoch": 4000,
                "reset_at_utc": "r2",
                "reset_at_local": "rl2",
            },
        ]

        def event(epoch: int, total: int, model: str = "swe-2-1-max") -> dict:
            return {
                "session_id": "s1",
                "project_name": "p1",
                "finished_at_epoch": epoch,
                "generation_model": model,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": total,
                "cache_creation_tokens": 0,
                "context_input_tokens": total,
                "total_tokens": total,
                "total_time_ms": 1000,
            }

        rows = build_rate_limit_recovery(
            [event(2100, 600), event(2500, 600), event(2600, 800, "other-model")],
            episodes,
        )
        free_row = next(row for row in rows if row["model_scope"] == "free_models")
        swe_row = next(row for row in rows if row["model_scope"] == "swe-2-1-max")
        self.assertAlmostEqual(free_row["hit_to_hit_minutes"], round(2200 / 60, 3))
        self.assertAlmostEqual(free_row["reset_to_second_hit_minutes"], round(1200 / 60, 3))
        self.assertEqual(free_row["window_total_tokens"], 1200)
        self.assertEqual(swe_row["window_total_tokens"], 1200)
        self.assertAlmostEqual(free_row["estimated_recovery_total_tokens_per_hour"], 3600)
        self.assertAlmostEqual(swe_row["estimated_recovery_total_tokens_per_hour"], 3600)
        self.assertAlmostEqual(free_row["smoothed_recovery_total_tokens_per_hour"], 3600)
        self.assertEqual(free_row["smoothing_pair_count"], 1)


    def test_month_end_reference_falls_back_to_last_day_with_note(self) -> None:
        shifted, adjusted = shift_months_clamped(__import__('datetime').date(2026, 3, 31), -1)
        self.assertEqual(shifted.isoformat(), '2026-02-28')
        self.assertTrue(adjusted)
        specs = reference_specs('daily', '2026-03-31')
        month = next(row for row in specs if row['kind'] == 'month_ago')
        self.assertEqual(month['key'], '2026-02-28')
        self.assertIn('上月无该日数', month['note'])

    def test_parse_nanosecond_timestamp(self) -> None:
        parsed = parse_iso_utc("2026-11-27T12:19:24.397937100Z")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.microsecond, 397937)


class MultiDeviceIdentityTests(unittest.TestCase):
    def test_account_catalog_maps_sessions_and_redacts_email_label(self) -> None:
        user = "user-0123456789abcdef0123456789abcdef"
        account = "account-abcdef0123456789abcdef0123456789"
        org = "org-fedcba0123456789fedcba0123456789"
        composite = f"{user}/devin-team${account}/{org}"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli = root / "cli"
            state_dir = root / "User" / "globalStorage"
            cli.mkdir(parents=True)
            state_dir.mkdir(parents=True)
            db_path = cli / "sessions.db"
            db_path.write_bytes(b"")
            state = sqlite3.connect(state_dir / "state.vscdb")
            state.execute("CREATE TABLE ItemTable (key TEXT UNIQUE, value BLOB)")
            state.execute(
                "INSERT INTO ItemTable VALUES ('devin.unleash.launchFlags', ?)",
                (json.dumps({"account": composite}),),
            )
            state.execute(
                f"INSERT INTO ItemTable VALUES ('windsurf.reactSettings.cachedPlanInfoData:{user}', ?)",
                (json.dumps({"accountIdentityText": "person@example.com - My Team"}),),
            )
            state.execute(
                f"INSERT INTO ItemTable VALUES ('devin.desktopShell.localSessionAnnotations.{org}', ?)",
                (json.dumps({"devin-acp/devin-cli/session-a": {}}),),
            )
            state.execute(
                f"INSERT INTO ItemTable VALUES ('devin.desktopShell.localSessionAnnotations.{NO_ACCOUNT_KEY}', ?)",
                (json.dumps({"devin-acp/devin-cli/session-local": {}}),),
            )
            state.commit()
            state.close()

            context = build_identity_context(db_path, device_id_override="device-test", device_label_override="测试机")

        self.assertEqual(context.active_account_key, composite)
        self.assertEqual(context.account_for_session("session-a"), (composite, "session-annotation"))
        self.assertEqual(context.account_for_session("session-local"), (NO_ACCOUNT_KEY, "session-annotation"))
        self.assertEqual(context.account_for_session("new-session"), (composite, "active-fallback"))
        label = context.accounts[composite]["account_label"]
        self.assertIn("My Team", label)
        self.assertNotIn("person@example.com", label)

    def test_fact_annotation_scopes_event_keys_by_device(self) -> None:
        context = build_identity_context(device_id_override="device-a", device_label_override="A")
        rows = [{"request_id": "req-1", "session_id": "s"}]
        first, _ = annotate_fact_rows(rows, context, "usage", "request_id")
        other_context = build_identity_context(device_id_override="device-b", device_label_override="B")
        second, _ = annotate_fact_rows(rows, other_context, "usage", "request_id")
        self.assertEqual(first[0]["event_key"], stable_event_key("usage", "device-a", "req-1"))
        self.assertNotEqual(first[0]["event_key"], second[0]["event_key"])
        self.assertEqual(first[0]["device_id"], "device-a")

    def test_dimension_summaries_group_by_device_and_account(self) -> None:
        def event(device: str, account: str, total: int) -> dict:
            return {
                "device_id": device,
                "account_key": account,
                "session_id": f"s-{device}-{account}",
                "project_name": "p",
                "generation_model": "swe-2-1-max",
                "finished_at_epoch": 100,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": total,
                "cache_creation_tokens": 0,
                "context_input_tokens": total,
                "total_tokens": total,
                "total_time_ms": 1000,
            }
        events = [event("d1", "a1", 100), event("d2", "a1", 200), event("d2", "a2", 300)]
        scopes = [{"scope": "all", "start_epoch": None, "end_epoch": None, "model_filter": None}]
        device_rows = [
            {"device_id": "d1", "device_label": "Device One", "hostname": "h1"},
            {"device_id": "d2", "device_label": "Device Two", "hostname": "h2"},
        ]
        account_rows = [
            {"account_key": "a1", "account_label": "Account One"},
            {"account_key": "a2", "account_label": "Account Two"},
        ]
        devices = summarize_devices(events, scopes, device_rows)
        accounts = summarize_accounts(events, scopes, account_rows)
        cross = summarize_device_accounts(events, scopes, device_rows, account_rows)
        self.assertEqual({row["device_id"]: row["total_tokens"] for row in devices}, {"d1": 100, "d2": 500})
        self.assertEqual({row["account_key"]: row["total_tokens"] for row in accounts}, {"a1": 300, "a2": 300})
        self.assertEqual(len(cross), 3)
        self.assertEqual(next(row for row in cross if row["device_id"] == "d2")["device_label"], "Device Two")


class ReplicationStorageTests(unittest.TestCase):
    def usage_row(self, device: str, request: str, total: int = 1) -> dict:
        row = {}
        for name, sql_type in USAGE_EVENT_SCHEMA:
            if name == "event_key":
                row[name] = stable_event_key("usage", device, request)
            elif sql_type.startswith("INTEGER"):
                row[name] = 0
            elif sql_type.startswith("REAL"):
                row[name] = None
            else:
                row[name] = ""
        row.update({
            "device_id": device,
            "account_key": "account-a",
            "account_attribution": "test",
            "request_id": request,
            "message_id": f"m-{request}",
            "session_id": f"s-{device}",
            "project_name": "p",
            "working_directory": "w",
            "finished_at_epoch": 100,
            "total_tokens": total,
        })
        return row

    def test_full_import_replaces_only_local_device_and_enqueues_local_facts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                remote = self.usage_row("remote-device", "req-remote", 10)
                local = self.usage_row("local-device", "req-local", 20)
                insert_rows(conn, "usage_events", [remote])
                replace_import_data(
                    conn,
                    [local],
                    [],
                    [],
                    {"imported_at_utc": "u", "source_db_path": "s", "usage_rows_seen": 1, "unique_generations": 1, "duplicate_rows_removed": 0, "rate_limit_rows": 0, "usage_conflicts": 0},
                    [],
                    [],
                    local_device_id="local-device",
                )
                facts = db_rows(conn, "SELECT device_id, request_id, total_tokens FROM usage_events ORDER BY device_id")
                status = get_sync_status(conn)
            finally:
                conn.close()
        self.assertEqual({row["request_id"] for row in facts}, {"req-remote", "req-local"})
        self.assertEqual(status["pending_rows"], 1)
        self.assertEqual(status["pending_by_table"], {"usage_events": 1})

    def rate_row(self, device: str, account: str, key: str, epoch: int = 100) -> dict:
        row = {}
        for name, sql_type in RATE_LIMIT_EVENT_SCHEMA:
            if name == "event_key":
                row[name] = stable_event_key("rate-limit", device, key)
            elif sql_type.startswith("INTEGER"):
                row[name] = 0
            else:
                row[name] = ""
        row.update({
            "device_id": device,
            "account_key": account,
            "account_attribution": "test",
            "timestamp_utc": "u",
            "timestamp_epoch": epoch,
            "timestamp_local": "l",
            "reset_at_epoch": epoch + 1800,
            "message": "rate limit",
            "source_file": "log",
            "line_number": 1,
        })
        return row

    def test_pg_upsert_uses_stable_key_conflict_and_center_sequence(self) -> None:
        class Cursor:
            def __init__(self):
                self.calls = []
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def executemany(self, sql, values):
                self.calls.append((sql, list(values)))
        class FakePg:
            def __init__(self):
                self.cursor_obj = Cursor()
            def cursor(self):
                return self.cursor_obj

        fake = FakePg()
        row = self.usage_row("device-a", "req-a", 10)
        count = _upsert_pg_rows(fake, "public", "usage_events", [row])
        sql, values = fake.cursor_obj.calls[0]
        self.assertEqual(count, 1)
        self.assertIn('ON CONFLICT ("event_key") DO UPDATE', sql)
        self.assertIn('nextval(\'"public"."devin_token_sync_seq"\')', sql)
        self.assertEqual(len(values), 1)
        self.assertEqual(len(values[0]), len(USAGE_EVENT_SCHEMA))

    def test_push_pending_preserves_outbox_when_batch_transaction_is_not_committed(self) -> None:
        class Transaction:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class Cursor:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def executemany(self, sql, values):
                pass

        class Info:
            transaction_status = 2

        class FakePg:
            info = Info()
            def transaction(self):
                return Transaction()
            def cursor(self):
                return Cursor()

        row = self.usage_row("device-a", "req-uncommitted", 10)
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                insert_rows(conn, "usage_events", [row])
                with conn:
                    enqueue_sync_rows(conn, "usage_events", [row])
                with self.assertRaises(PgSyncError) as raised:
                    push_pending(conn, FakePg(), PgSyncConfig(dsn="fake", batch_size=10))
                outbox = db_rows(conn, "SELECT attempts, last_error FROM sync_outbox")
            finally:
                conn.close()
        self.assertIn("did not return to idle", str(raised.exception))
        self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox[0]["attempts"], 1)
        self.assertIn("preserving outbox", outbox[0]["last_error"])

    def test_pull_changes_inserts_remote_rows_without_reenqueue_and_rebuilds_episodes(self) -> None:
        class Result:
            def __init__(self, rows):
                self.rows = rows
            def fetchall(self):
                return self.rows
            def fetchone(self):
                return self.rows[0] if self.rows else None

        class FakePg:
            def __init__(self, usage, rate):
                self.usage = usage
                self.rate = rate
                self.returned = set()
            def execute(self, sql, params=()):
                if "COALESCE(MAX" in sql:
                    return Result([{"max_seq": 10}])
                table = None
                if "devin_token_usage_events" in sql:
                    table = "usage"
                elif "devin_token_rate_limit_events" in sql:
                    table = "rate"
                if table is None or table in self.returned:
                    return Result([])
                self.returned.add(table)
                return Result(self.usage if table == "usage" else self.rate)

        remote_usage = self.usage_row("remote-device", "req-remote", 10)
        remote_usage["sync_seq"] = 8
        remote_rate = self.rate_row("remote-device", "account-a", "hit-remote", 100)
        remote_rate["sync_seq"] = 9
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                result = pull_changes(
                    conn,
                    FakePg([remote_usage], [remote_rate]),
                    PgSyncConfig(dsn="fake", batch_size=10, pull_overlap_seq=2),
                    full=True,
                )
                usage_count = conn.execute("SELECT COUNT(*) FROM usage_events WHERE device_id='remote-device'").fetchone()[0]
                episode_count = conn.execute("SELECT COUNT(*) FROM rate_limit_episodes WHERE account_key='account-a'").fetchone()[0]
                pending = conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
            finally:
                conn.close()
        self.assertEqual(result["last_pull_seq"], 10)
        self.assertEqual(usage_count, 1)
        self.assertEqual(episode_count, 1)
        self.assertEqual(pending, 0)

    def test_analysis_dirty_state_tracks_clean_day_and_cross_midnight_refresh(self) -> None:
        day_start = local_day_start_epoch(date(2026, 11, 28))
        next_day = local_day_start_epoch(date(2026, 11, 29))
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                initial = analysis_needs_rebuild(conn, reference_epoch=day_start)
                with conn:
                    conn.execute("INSERT INTO summary_scopes (scope, label) VALUES (?, ?)", ("current_day_all", "today"))
                    mark_analysis_clean(conn, reference_epoch=day_start)
                clean_same_day = analysis_needs_rebuild(conn, reference_epoch=day_start + 3600)
                clean_next_day = analysis_needs_rebuild(conn, reference_epoch=next_day + 3600)
                with conn:
                    mark_analysis_dirty(conn)
                dirty_same_day = analysis_needs_rebuild(conn, reference_epoch=day_start + 7200)
            finally:
                conn.close()
        self.assertTrue(initial)
        self.assertFalse(clean_same_day)
        self.assertTrue(clean_next_day)
        self.assertTrue(dirty_same_day)

    def test_insert_missing_rows_deduplicates_against_existing_keys(self) -> None:
        first = self.usage_row("device-a", "req-a", 10)
        duplicate = self.usage_row("device-a", "req-a", 99)
        second = self.usage_row("device-a", "req-b", 20)
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                with conn:
                    inserted_first = insert_missing_rows(conn, "usage_events", [first], "event_key")
                    inserted_second = insert_missing_rows(conn, "usage_events", [duplicate, second], "event_key")
                rows = db_rows(conn, "SELECT request_id, total_tokens FROM usage_events ORDER BY request_id")
            finally:
                conn.close()
        self.assertEqual(len(inserted_first), 1)
        self.assertEqual([row["request_id"] for row in inserted_second], ["req-b"])
        self.assertEqual(rows, [
            {"request_id": "req-a", "total_tokens": 10},
            {"request_id": "req-b", "total_tokens": 20},
        ])

    def test_insert_pulled_rows_skips_unchanged_rows_and_marks_only_real_changes_dirty(self) -> None:
        row = self.usage_row("remote-device", "req-remote", 10)
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                first = _insert_pulled_rows(conn, "usage_events", [row])
                first_dirty = get_sync_meta(conn, "analysis_dirty")
                with conn:
                    set_sync_meta(conn, "analysis_dirty", "0")
                second = _insert_pulled_rows(conn, "usage_events", [row])
                second_dirty = get_sync_meta(conn, "analysis_dirty")
                changed = dict(row)
                changed["total_tokens"] = 11
                third = _insert_pulled_rows(conn, "usage_events", [changed])
                third_dirty = get_sync_meta(conn, "analysis_dirty")
                stored = db_rows(conn, "SELECT request_id, total_tokens FROM usage_events")
            finally:
                conn.close()
        self.assertEqual(first, 1)
        self.assertEqual(first_dirty, "1")
        self.assertEqual(second, 0)
        self.assertEqual(second_dirty, "0")
        self.assertEqual(third, 1)
        self.assertEqual(third_dirty, "1")
        self.assertEqual(stored, [{"request_id": "req-remote", "total_tokens": 11}])

    def test_insert_pulled_dimension_rows_ignore_non_analysis_timestamp_only_changes(self) -> None:
        row = {
            "account_key": "account-a",
            "user_id": "user-a",
            "team_account_id": "team-a",
            "org_id": "org-a",
            "account_label": "Account A",
            "first_seen_at_utc": "first",
            "last_seen_at_utc": "last-1",
        }
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                first = _insert_pulled_rows(conn, "accounts", [row])
                with conn:
                    set_sync_meta(conn, "analysis_dirty", "0")
                timestamp_only = dict(row)
                timestamp_only["last_seen_at_utc"] = "last-2"
                second = _insert_pulled_rows(conn, "accounts", [timestamp_only])
                timestamp_dirty = get_sync_meta(conn, "analysis_dirty")
                label_changed = dict(timestamp_only)
                label_changed["account_label"] = "Account A2"
                third = _insert_pulled_rows(conn, "accounts", [label_changed])
                label_dirty = get_sync_meta(conn, "analysis_dirty")
            finally:
                conn.close()
        self.assertEqual(first, 1)
        self.assertEqual(second, 1)
        self.assertEqual(timestamp_dirty, "0")
        self.assertEqual(third, 1)
        self.assertEqual(label_dirty, "1")

    def test_pg_schema_validation_and_error_redaction(self) -> None:
        self.assertEqual(validate_pg_schema("public"), "public")
        with self.assertRaises(PgSyncError):
            validate_pg_schema("bad-schema;drop")
        leak_shaped_text = "password=secret postgresql://" + "user:secret" + "@example/db"
        sanitized = sanitize_sync_error(RuntimeError(leak_shaped_text))
        self.assertNotIn("secret", sanitized)
        self.assertIn("<redacted>", sanitized)

    def test_pg_manage_schema_config_is_cli_only_opt_in(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            default_config = resolve_pg_sync_config(config={})
            file_config = resolve_pg_sync_config(config={"pg_manage_schema": True})
            cli_config = resolve_pg_sync_config(cli_manage_schema=True, config={})
        with mock.patch.dict(os.environ, {"DEVIN_TOKENS_PG_MANAGE_SCHEMA": "1"}, clear=True):
            env_config = resolve_pg_sync_config(config={})
        self.assertFalse(default_config.manage_schema)
        self.assertEqual(default_config.schema, "devin_tokens")
        self.assertFalse(file_config.manage_schema)
        self.assertFalse(env_config.manage_schema)
        self.assertTrue(cli_config.manage_schema)

    def test_inject_dsn_credentials_percent_encodes_and_replaces_userinfo(self) -> None:
        injected = inject_dsn_credentials(
            "postgresql://db.example.com:5433/projectdb?sslmode=require",
            "user name",
            "p@ss:word/with?chars",
        )
        userinfo = lambda userinfo_body, rest: "postgresql://" + userinfo_body + "@" + rest
        self.assertEqual(
            injected,
            userinfo("user%20name:p%40ss%3Aword%2Fwith%3Fchars", "db.example.com:5433/projectdb?sslmode=require"),
        )

        replaced = inject_dsn_credentials("postgresql://olduser@db.example.com/projectdb", "u", "p")
        self.assertEqual(replaced, userinfo("u:p", "db.example.com/projectdb"))

        postgres_scheme = inject_dsn_credentials("postgres://db.example.com/projectdb", "u", "p")
        self.assertEqual(postgres_scheme, "postgres://" + "u:p" + "@db.example.com/projectdb")

    def test_inject_dsn_credentials_rejects_non_uri_dsn(self) -> None:
        with self.assertRaises(ValueError):
            inject_dsn_credentials("host=db.example.com dbname=projectdb", "u", "p")
        with self.assertRaises(ValueError):
            inject_dsn_credentials("postgresql:///projectdb", "u", "p")

    def test_pg_password_credential_resolution_precedence(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            default_config = resolve_pg_sync_config(config={})
            file_config = resolve_pg_sync_config(config={"pg_password_credential": "file-target"})
            cli_config = resolve_pg_sync_config(cli_password_credential="cli-target", config={"pg_password_credential": "file-target"})
        with mock.patch.dict(os.environ, {"DEVIN_TOKENS_PG_PASSWORD_CREDENTIAL": "env-target"}, clear=True):
            env_config = resolve_pg_sync_config(config={"pg_password_credential": "file-target"})
        self.assertIsNone(default_config.password_credential)
        self.assertEqual(file_config.password_credential, "file-target")
        self.assertEqual(env_config.password_credential, "env-target")
        self.assertEqual(cli_config.password_credential, "cli-target")

    def test_connect_postgres_missing_credential_fails_without_secret_or_network(self) -> None:
        config = PgSyncConfig(
            dsn="postgresql://db.invalid:5432/projectdb",
            password_credential="devin-token-analytics/test/definitely-missing-4d0b1d2c-cred",
        )
        with self.assertRaises(PgSyncError) as raised:
            _connect_postgres(config)
        message = str(raised.exception)
        self.assertIn("credential", message.lower())
        self.assertNotIn("db.invalid:5432/projectdb@", message)

    def test_connect_postgres_uses_autocommit_so_batch_transactions_commit(self) -> None:
        import psycopg

        sentinel = object()
        with mock.patch.object(psycopg, "connect", return_value=sentinel) as connect_mock:
            result = _connect_postgres(PgSyncConfig(dsn="postgresql://db.invalid:5432/projectdb"))
        self.assertIs(result, sentinel)
        self.assertEqual(connect_mock.call_args.args[0], "postgresql://db.invalid:5432/projectdb")
        self.assertIs(connect_mock.call_args.kwargs["autocommit"], True)

    def test_pg_schema_readiness_checks_expected_objects(self) -> None:
        class Result:
            def __init__(self, rows):
                self.rows = rows

            def fetchone(self):
                return self.rows[0] if self.rows else None

            def fetchall(self):
                return self.rows

        class FakeInformationSchema:
            def __init__(self, column_rows, include_schema=True, include_sequence=True):
                self.column_rows = column_rows
                self.include_schema = include_schema
                self.include_sequence = include_sequence

            def execute(self, sql, params=()):
                if "information_schema.schemata" in sql:
                    return Result([{"schema_name": params[0]}] if self.include_schema else [])
                if "information_schema.sequences" in sql:
                    return Result([{"sequence_name": params[1]}] if self.include_sequence else [])
                if "information_schema.columns" in sql:
                    return Result(self.column_rows)
                raise AssertionError(f"unexpected SQL: {sql}")

        complete_columns = [
            {"table_name": PG_TABLE_NAMES[table], "column_name": column}
            for table in PUSH_ORDER
            for column in [*_sqlite_columns(table), "sync_seq"]
        ]
        self.assertEqual(pg_schema_missing_objects(FakeInformationSchema(complete_columns), "devin_tokens"), [])

        missing = pg_schema_missing_objects(
            FakeInformationSchema([], include_sequence=False),
            "devin_tokens",
        )
        self.assertIn("sequence devin_tokens.devin_token_sync_seq", missing)
        self.assertIn("table devin_tokens.devin_token_usage_events", missing)
        self.assertIn("table devin_tokens.devin_token_accounts", missing)

        self.assertEqual(
            pg_schema_missing_objects(FakeInformationSchema([], include_schema=False), "devin_tokens"),
            ["schema devin_tokens"],
        )

    def test_pg_runtime_privilege_check_requires_dml_but_not_delete(self) -> None:
        class Result:
            def __init__(self, rows):
                self.rows = rows

            def fetchall(self):
                return self.rows

        class FakePrivilegePg:
            def __init__(self, denied):
                self.denied = denied
                self.sql = ""
                self.params = ()

            def execute(self, sql, params=()):
                self.sql = sql
                self.params = params
                rows = []
                for index in range(0, len(params), 2):
                    check_name = params[index]
                    rows.append({"check_name": check_name, "allowed": check_name not in self.denied})
                return Result(rows)

        fake = FakePrivilegePg({"sequence_usage", "usage_events_insert", "accounts_update"})
        missing = pg_schema_missing_runtime_privileges(fake, "devin_tokens")
        self.assertIn("USAGE on sequence devin_tokens.devin_token_sync_seq", missing)
        self.assertIn("INSERT on table devin_tokens.devin_token_usage_events", missing)
        self.assertIn("UPDATE on table devin_tokens.devin_token_accounts", missing)
        self.assertIn("has_schema_privilege", fake.sql)
        self.assertIn("has_sequence_privilege", fake.sql)
        self.assertIn("has_table_privilege", fake.sql)
        self.assertNotIn("DELETE", fake.sql)
        self.assertIn('"devin_tokens"."devin_token_usage_events"', fake.params)

        self.assertEqual(pg_schema_missing_runtime_privileges(FakePrivilegePg(set()), "devin_tokens"), [])

    def test_sync_once_schema_management_is_opt_in(self) -> None:
        class FakePg:
            def close(self):
                pass

        for manage_schema in (False, True):
            with self.subTest(manage_schema=manage_schema), tempfile.TemporaryDirectory() as tmp:
                conn = connect(Path(tmp) / "analytics.db")
                fake_pg = FakePg()
                try:
                    with (
                        mock.patch("devin_token_analytics.pgsql_sync._connect_postgres", return_value=fake_pg),
                        mock.patch("devin_token_analytics.pgsql_sync.ensure_pg_schema") as ensure_schema,
                        mock.patch("devin_token_analytics.pgsql_sync.assert_pg_schema_ready") as assert_ready,
                        mock.patch("devin_token_analytics.pgsql_sync.reconcile_full", return_value={}),
                        mock.patch("devin_token_analytics.pgsql_sync.push_pending", return_value={}),
                        mock.patch("devin_token_analytics.pgsql_sync.pull_changes", return_value={"pulled": {}}),
                    ):
                        result = sync_once(
                            conn,
                            PgSyncConfig(dsn="fake", schema="devin_tokens", manage_schema=manage_schema),
                        )
                finally:
                    conn.close()
                self.assertTrue(result["ok"])
                if manage_schema:
                    ensure_schema.assert_called_once_with(fake_pg, "devin_tokens")
                    assert_ready.assert_not_called()
                else:
                    ensure_schema.assert_not_called()
                    assert_ready.assert_called_once_with(fake_pg, "devin_tokens")

    def test_pgsql_manual_setup_scripts_are_positive_only(self) -> None:
        script_dir = ROOT / "scripts" / "pgsql"
        cluster_sql = (script_dir / "01_cluster_init.sql").read_text(encoding="utf-8")
        privileges_sql = (script_dir / "02_project_privileges.sql").read_text(encoding="utf-8")
        executable_lines = []
        for line in [*cluster_sql.splitlines(), *privileges_sql.splitlines()]:
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            executable_lines.append(stripped.upper())
        executable_sql = "\n".join(executable_lines)

        self.assertNotIn("REVOKE", executable_sql)
        self.assertNotIn("DROP ", executable_sql)
        self.assertNotIn("TRUNCATE", executable_sql)
        self.assertIn("CREATE ROLE", cluster_sql)
        self.assertIn("CREATE DATABASE", cluster_sql)
        self.assertIn("GRANT CONNECT ON DATABASE", cluster_sql)
        self.assertIn("GRANT SELECT, INSERT, UPDATE ON ALL TABLES", privileges_sql)
        self.assertIn("GRANT USAGE ON ALL SEQUENCES", privileges_sql)
        self.assertIn("ALTER DEFAULT PRIVILEGES", privileges_sql)

        python_sources = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (ROOT / "src").rglob("*.py")
        )
        self.assertNotIn("scripts/pgsql", python_sources)
        self.assertNotIn("01_cluster_init.sql", python_sources)
        self.assertNotIn("02_project_privileges.sql", python_sources)

    def test_no_privacy_data_or_secrets_tracked_in_git(self) -> None:
        import re
        import subprocess

        try:
            result = subprocess.run(
                ["git", "ls-files"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except (OSError, subprocess.TimeoutExpired):
            self.skipTest("git is not available")
        if result.returncode != 0:
            self.skipTest("not running inside a git checkout")

        tracked = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        forbidden_name = re.compile(
            r"(^|/)(data|reports)/|"
            r"\.(sqlite3?|db|db-wal|db-shm|sqlite-wal|sqlite-shm|csv)$|"
            r"(^|/)\.env(\.|$)|"
            r"devin-token-analytics-pg-credentials-transfer\.md$|"
            r"sessions\.db",
            re.IGNORECASE,
        )
        offenders = [path for path in tracked if forbidden_name.search(path)]
        self.assertEqual(offenders, [], f"privacy-sensitive files tracked in git: {offenders}")

        secret_patterns = [
            re.compile(r"postgres(?:ql)?://[^/\s:@]+:[^@\s]+@"),
            re.compile(r"pgacl_at_[A-Za-z0-9_-]+"),
        ]
        leaked = []
        credential_transfer_marker = "BEGIN DEVIN-TOKEN-ANALYTICS-PG-CREDENTIAL-TRANSFER"
        for path in tracked:
            full = ROOT / path
            if not full.is_file() or full.stat().st_size > 2_000_000:
                continue
            try:
                content = full.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            is_forbidden = any(pattern.search(content) for pattern in secret_patterns)
            if path.lower().endswith(".md") and credential_transfer_marker in content:
                is_forbidden = True
            if is_forbidden:
                leaked.append(path)
        self.assertEqual(leaked, [], f"tracked files contain secret-shaped strings: {leaked}")

    def test_dimension_ui_static_elements_exist(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('data-page="dimension"', index_html)
        self.assertIn('id="dimension-scope"', index_html)
        self.assertIn('id="pg-status"', index_html)
        self.assertIn("renderDimensions", app_js)
        self.assertIn("device_accounts", app_js)
        self.assertIn("sync_status", app_js)


class PricingSnapshotGeneratorTests(unittest.TestCase):
    def test_merge_rates_pins_only_standard_speed_swe_variants(self) -> None:
        cli_rates = {
            "swe-2-1-max": (2.0, 0.2, None, 10.0),
            "swe-2-flash-medium": (0.075, 0.0075, None, 0.375),
        }
        speed_uids = (
            "swe-2-1-max-priority",
            "swe-2-1-max-fast",
            "swe-2-1-max-lightning",
            "swe-2-flash-medium-priority",
            "swe-2-flash-medium-fast",
            "swe-2-flash-medium-lightning",
        )
        for uid in speed_uids:
            cli_rates[uid] = (9.0, 0.9, None, 45.0)

        merged, sources = merge_rates(cli_rates, {})

        self.assertEqual(merged["swe-2-1-max"], SWE_DISCOUNTED_RATES)
        self.assertEqual(sources["swe-2-1-max"], SWE_DISCOUNT_NOTE)
        self.assertEqual(merged["swe-2-flash-medium"], SWE_FLASH_STANDARD_RATES)
        self.assertEqual(sources["swe-2-flash-medium"], SWE_FLASH_NOTE)
        for uid in speed_uids:
            self.assertEqual(merged[uid], (9.0, 0.9, None, 45.0), uid)
            self.assertEqual(sources[uid], "cli-only", uid)

    def test_validate_snapshot_rejects_speed_variant_pinned_to_free_model_rate(self) -> None:
        snapshot = pricing_snapshot_with_added_model("swe-2-1-max-priority")
        snapshot.rates["swe-2-1-max-priority"] = SWE_DISCOUNTED_RATES
        snapshot.sources["swe-2-1-max-priority"] = SWE_DISCOUNT_NOTE
        with self.assertRaises(PricingSnapshotError):
            validate_snapshot(snapshot)

    def test_snapshot_json_roundtrip_preserves_full_catalog(self) -> None:
        snapshot = embedded_pricing_snapshot()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pricing_snapshot.json"
            write_snapshot_json(snapshot, path)
            loaded = read_snapshot_json(path)
        self.assertEqual(loaded.rates, snapshot.rates)
        self.assertEqual(loaded.sources, snapshot.sources)
        self.assertEqual(loaded.tiers, snapshot.tiers)
        self.assertEqual(loaded.generated_on, snapshot.generated_on)

    def test_read_snapshot_json_rejects_non_finite_rates_and_bad_dates(self) -> None:
        snapshot = embedded_pricing_snapshot()
        payload = snapshot.as_json_dict()
        first_uid = sorted(payload["rates"])[0]
        with tempfile.TemporaryDirectory() as tmp:
            bad_rate_path = Path(tmp) / "bad-rate.json"
            bad_rate = json.loads(json.dumps(payload))
            bad_rate["rates"][first_uid][0] = float("nan")
            bad_rate_path.write_text(json.dumps(bad_rate), encoding="utf-8")
            with self.assertRaises(PricingSnapshotError):
                read_snapshot_json(bad_rate_path)

            bad_date_path = Path(tmp) / "bad-date.json"
            bad_date = json.loads(json.dumps(payload))
            bad_date["generated_on"] = "not-a-date"
            bad_date_path.write_text(json.dumps(bad_date), encoding="utf-8")
            with self.assertRaises(PricingSnapshotError):
                read_snapshot_json(bad_date_path)

    def test_generate_writes_valid_module_and_runtime_override_artifacts(self) -> None:
        snapshot = embedded_pricing_snapshot()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module_path = root / "pricing_data.py"
            override_path = root / "pricing_snapshot.json"
            with mock.patch("devin_token_analytics.pricing_snapshot.collect_pricing_snapshot", return_value=snapshot):
                result = generate_pricing_snapshot(
                    module_output_path=module_path,
                    runtime_override_path=override_path,
                    module_required=True,
                )

            self.assertTrue(result.module_written)
            self.assertTrue(result.runtime_override_written)
            module_text = module_path.read_text(encoding="utf-8")
            compile(module_text, str(module_path), "exec")
            self.assertIn("MODEL_COST_TIERS", module_text)
            self.assertEqual(read_snapshot_json(override_path).rates, snapshot.rates)

    def test_diff_snapshots_reports_old_model_rate_audit(self) -> None:
        before = PricingSnapshot(
            rates={
                "old-same": (1.0, 0.1, 1.25, 2.0),
                "old-changed": (2.0, 0.2, 2.5, 4.0),
                "old-removed": (3.0, 0.3, 3.75, 6.0),
            },
            sources={"old-same": "cli+docs", "old-changed": "cli+docs", "old-removed": "cli+docs"},
            tiers={"old-same": "Low cost", "old-changed": "Med cost", "old-removed": "High cost"},
            generated_on="2026-01-01",
        )
        after = PricingSnapshot(
            rates={
                "old-same": (1.0, 0.1, 1.25, 2.0),
                "old-changed": (2.5, 0.25, 3.0, 5.0),
                "new-model": (4.0, 0.4, None, 8.0),
            },
            sources={"old-same": "cli+docs", "old-changed": "cli+docs", "new-model": "cli-only"},
            tiers={"old-same": "Low cost", "old-changed": "High cost", "new-model": "Med cost"},
            generated_on="2026-01-02",
        )

        audit = diff_snapshots(before, after)

        self.assertEqual(audit["old_model_count"], 2)
        self.assertEqual(audit["unchanged_old_rate_count"], 1)
        self.assertEqual(audit["added_count"], 1)
        self.assertEqual(audit["removed_count"], 1)
        self.assertEqual(audit["rate_change_count"], 1)
        self.assertEqual(audit["tier_change_count"], 1)
        self.assertEqual(audit["rate_changes"][0]["model_uid"], "old-changed")
        self.assertEqual(audit["added_models"][0]["model_uid"], "new-model")


class PricingTests(unittest.TestCase):
    def usage_row(self, request: str, model: str, day: str, input_tokens: int, output_tokens: int, cache_read: int, cache_creation: int) -> dict:
        row = {}
        for name, sql_type in USAGE_EVENT_SCHEMA:
            if name == "event_key":
                row[name] = stable_event_key("usage", "device-a", request)
            elif sql_type.startswith("INTEGER"):
                row[name] = 0
            elif sql_type.startswith("REAL"):
                row[name] = None
            else:
                row[name] = ""
        year, month, dom = (int(part) for part in day.split("-"))
        row.update({
            "device_id": "device-a",
            "account_key": "account-a",
            "account_attribution": "test",
            "request_id": request,
            "message_id": f"m-{request}",
            "session_id": "s-a",
            "project_name": "p",
            "working_directory": "w",
            "generation_model": model,
            "finished_at_epoch": local_day_start_epoch(date(year, month, dom)) + 3600,
            "event_date_local": day,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read,
            "cache_creation_tokens": cache_creation,
            "total_tokens": input_tokens + output_tokens + cache_read + cache_creation,
        })
        return row

    def test_swe_free_variants_are_pinned_to_discounted_rates(self) -> None:
        for uid in ("swe-2-1-max", "swe-2-1-high", "swe-2-1-medium", "swe-2-max", "swe-2-high", "swe-2-medium"):
            card = lookup_rate_card(uid)
            self.assertIsNotNone(card, uid)
            self.assertEqual((card.input, card.cache_read, card.output), (0.5, 0.05, 2.5), uid)
            self.assertEqual(card.source, "swe-promo-pinned", uid)

    def test_swe_lightning_variants_use_official_rates_not_discount(self) -> None:
        card = lookup_rate_card("swe-2-1-max-lightning")
        self.assertIsNotNone(card)
        self.assertEqual((card.input, card.output), (5.0, 25.0))
        self.assertNotEqual(card.source, "swe-promo-pinned")

    def test_paid_models_use_devin_official_rates_with_short_cache_write(self) -> None:
        card = lookup_rate_card("claude-opus-5-5-high")
        self.assertIsNotNone(card)
        self.assertEqual((card.input, card.cache_read, card.cache_write, card.output), (4.0, 0.2, 5.0, 20.0))
        fast = lookup_rate_card("claude-opus-5-5-high-fast")
        self.assertEqual((fast.input, fast.cache_write, fast.output), (8.0, 10.0, 40.0))

    def test_flash_uses_standard_rates_not_expired_launch_promo(self) -> None:
        card = lookup_rate_card("swe-2-flash-medium")
        self.assertIsNotNone(card)
        self.assertEqual((card.input, card.cache_read, card.cache_write, card.output), (0.1, 0.01, 0.125, 0.5))

    def test_new_models_use_current_cli_official_rates(self) -> None:
        helium = lookup_rate_card("gemini-helium-xhigh")
        self.assertIsNotNone(helium)
        self.assertEqual((helium.input, helium.cache_read, helium.cache_write, helium.output), (1.5, 0.08, None, 7.5))
        self.assertEqual(helium.cost_class, "usage")

        astra = lookup_rate_card("gpt-6-3-astra-high")
        self.assertEqual((astra.input, astra.output), (8.0, 40.0))
        astra_priority = lookup_rate_card("gpt-6-3-astra-high-priority")
        self.assertEqual((astra_priority.input, astra_priority.output), (16.0, 80.0))

        deepseek = lookup_rate_card("deepseek-v4-1-flash-1214-high")
        self.assertEqual((deepseek.input, deepseek.cache_read, deepseek.output), (0.3, 0.01, 1.2))
        self.assertIsNone(deepseek.cache_write)

    def test_swe_priority_variants_use_live_rates_and_usage_class_not_free_pins(self) -> None:
        card = lookup_rate_card("swe-2-1-max-priority")
        self.assertIsNotNone(card)
        self.assertEqual((card.input, card.cache_read, card.cache_write, card.output), (0.5, 0.05, None, 2.5))
        self.assertEqual(card.source, "cli-only")
        self.assertEqual(card.cost_tier, "Med cost")
        self.assertEqual(card.cost_class, "usage")

        flash = lookup_rate_card("swe-2-flash-medium-priority")
        self.assertEqual((flash.input, flash.cache_read, flash.cache_write, flash.output), (0.1, 0.01, None, 0.5))
        self.assertEqual(flash.source, "cli-only")
        self.assertEqual(flash.cost_class, "usage")

    def test_fusion_resolves_to_lead_model_rates(self) -> None:
        card = lookup_rate_card("fusion-claude-opus-5-low-sidekick-claude-haiku-5-5-medium")
        self.assertIsNotNone(card)
        self.assertEqual(card.approximation, "fusion-lead-rate")
        lead = lookup_rate_card("claude-opus-5-low")
        self.assertEqual((card.input, card.output), (lead.input, lead.output))

    def test_unknown_variant_falls_back_to_family_base_rate(self) -> None:
        card = lookup_rate_card("claude-opus-5-5-ultra")
        self.assertIsNotNone(card)
        self.assertEqual(card.approximation, "family-base-rate")
        self.assertEqual((card.input, card.cache_read, card.cache_write, card.output), (4.0, 0.2, 5.0, 20.0))
        fast = lookup_rate_card("claude-opus-5-5-ultra-fast")
        self.assertIsNotNone(fast)
        self.assertEqual((fast.input, fast.output), (8.0, 40.0))

    def test_unknown_future_family_stays_unpriced(self) -> None:
        self.assertIsNone(lookup_rate_card("claude-opus-6-0-high"))
        self.assertIsNone(lookup_rate_card("kimi-k2-8"))

    def test_family_fallback_never_crosses_subfamily_boundaries(self) -> None:
        flash = lookup_rate_card("swe-2-flash")
        self.assertIsNotNone(flash)
        self.assertEqual((flash.input, flash.output), (0.1, 0.5), "bare flash must not inherit swe-2/swe-2.1 discount rates")
        self.assertEqual(flash.rate_uid, "swe-2-flash-high")
        carbon = lookup_rate_card("gemini-4-carbon")
        self.assertIsNotNone(carbon)
        self.assertTrue(carbon.rate_uid.startswith("gemini-4-carbon"), "bare carbon must not borrow argon/hydrogen/neon rates")
        swe2 = lookup_rate_card("swe-2")
        self.assertIsNotNone(swe2)
        self.assertEqual((swe2.input, swe2.output), (0.5, 2.5), "bare swe-2 resolves to the discount-pinned family")
        ultra_fast = lookup_rate_card("claude-opus-5-5-ultra-fast")
        self.assertEqual((ultra_fast.input, ultra_fast.output), (8.0, 40.0), "fast variants prefer same-speed sibling rates")

    def test_unpriced_models_do_not_pretend_zero_cost(self) -> None:
        self.assertIsNone(lookup_rate_card("compactor"))
        cost = cost_for_usage("compactor", 10**6, 10**6, 10**6, 10**6)
        self.assertFalse(cost.priced)
        self.assertEqual(cost.total_cost, 0.0)
        self.assertIsNone(lookup_rate_card("totally-unknown-future-model"))

    def test_cost_math_follows_vendor_billing_components(self) -> None:
        cost = cost_for_usage("claude-opus-5-5-high", 2_000_000, 1_000_000, 10_000_000, 1_000_000)
        self.assertTrue(cost.priced)
        self.assertAlmostEqual(cost.input_cost, 8.0)
        self.assertAlmostEqual(cost.cache_read_cost, 2.0)
        self.assertAlmostEqual(cost.cache_write_cost, 5.0)
        self.assertAlmostEqual(cost.output_cost, 20.0)
        self.assertAlmostEqual(cost.total_cost, 35.0)
        self.assertEqual(cost.cache_write_unpriced_tokens, 0)

    def test_missing_cache_write_rate_is_flagged_not_zeroed(self) -> None:
        card = lookup_rate_card("gemini-4-carbon-high")
        self.assertIsNotNone(card)
        self.assertIsNone(card.cache_write)
        cost = cost_for_usage("gemini-4-carbon-high", 1000, 1000, 1000, 5000)
        self.assertTrue(cost.priced)
        self.assertEqual(cost.cache_write_cost, 0.0)
        self.assertEqual(cost.cache_write_unpriced_tokens, 5000)

    def test_pricing_snapshot_shape_and_coverage(self) -> None:
        self.assertGreater(len(MODEL_RATES), 200)
        for uid, rates in MODEL_RATES.items():
            self.assertEqual(len(rates), 4, uid)
            self.assertIn(uid, RATE_SOURCES, uid)
        for required in (
            "swe-2-1-max",
            "swe-2-max",
            "claude-opus-5-5-high",
            "gemini-4-carbon-high",
            "gemini-helium-xhigh",
            "gpt-6-3-astra-high",
            "deepseek-v4-1-flash-1214-high",
            "swe-2-1-max-priority",
        ):
            self.assertIn(required, MODEL_RATES)
        self.assertNotIn("compactor", MODEL_RATES)
        self.assertFalse(any(uid.startswith("fusion-") for uid in MODEL_RATES))

    def test_cost_analysis_aggregates_per_day_and_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                rows = [
                    self.usage_row("r1", "swe-2-1-max", "2026-12-09", 1_000_000, 1_000_000, 10_000_000, 0),
                    self.usage_row("r2", "swe-2-1-max", "2026-12-09", 1_000_000, 1_000_000, 10_000_000, 0),
                    self.usage_row("r3", "claude-opus-5-5-high", "2026-12-09", 1_000_000, 1_000_000, 0, 1_000_000),
                    self.usage_row("r4", "swe-2-1-max", "2026-12-08", 2_000_000, 0, 0, 0),
                    self.usage_row("r5", "compactor", "2026-12-08", 5_000_000, 1_000_000, 0, 0),
                ]
                with conn:
                    insert_rows(conn, "usage_events", rows)
                result = build_cost_analysis(conn)
            finally:
                conn.close()

        self.assertEqual(result["unpriced_models"], ["compactor"])
        by_date = {row["date"]: row for row in result["daily"]}
        day9 = by_date["2026-12-09"]
        # swe: 2 rows x (1M in + 10M cr + 1M out) = 2 x (0.5 + 0.5 + 2.5) = 7.0
        # claude: 1M in x 4 + 1M cw x 5 + 1M out x 20 = 4 + 5 + 20 = 29.0
        self.assertAlmostEqual(day9["total_cost_usd"], 36.0, places=4)
        self.assertEqual(day9["generations"], 3)
        day8 = by_date["2026-12-08"]
        # swe: 2M in x 0.5 = 1.0; compactor unpriced contributes nothing
        self.assertAlmostEqual(day8["total_cost_usd"], 1.0, places=4)
        self.assertTrue(day8["has_unpriced"])
        self.assertFalse(day9["has_unpriced"])
        self.assertAlmostEqual(result["total_cost_usd"], 37.0, places=4)
        models = {row["model"]: row for row in result["by_model"]}
        self.assertAlmostEqual(models["swe-2-1-max"]["total_cost_usd"], 8.0, places=4)
        self.assertEqual(models["compactor"]["priced"], False)
        self.assertEqual(models["swe-2-1-max"]["rate_card"]["source"], "swe-promo-pinned")

    def test_costs_endpoint_serves_cost_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_path = root / "source.db"
            source = sqlite3.connect(source_path)
            source.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, working_directory TEXT NOT NULL, model TEXT NOT NULL, title TEXT)")
            source.commit()
            source.close()

            sqlite_path = root / "analytics.db"
            conn = connect(sqlite_path)
            try:
                with conn:
                    insert_rows(conn, "usage_events", [
                        self.usage_row("r1", "swe-2-max", "2026-12-09", 1_000_000, 1_000_000, 0, 0),
                    ])
            finally:
                conn.close()

            web_root = root / "web"
            web_root.mkdir()
            (web_root / "index.html").write_text("<html></html>", encoding="utf-8")
            report_path = root / "report.md"
            report_path.write_text("# report", encoding="utf-8")
            handler = make_handler(source_path, root / "logs", sqlite_path, report_path, web_root)
            server = WebUIHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, name="test-webui-costs", daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/api/costs"
                with urllib.request.urlopen(url, timeout=3) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                self.assertEqual(payload["unpriced_models"], [])
                self.assertAlmostEqual(payload["total_cost_usd"], 3.0, places=4)
                self.assertEqual(payload["daily"][0]["date"], "2026-12-09")
                self.assertIn("pricing_meta", payload)
                self.assertTrue(any("折扣价" in rule for rule in payload["pricing_meta"]["rules"]))
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

    def test_cost_class_comes_from_official_cost_tier(self) -> None:
        for uid in ("swe-2-1-max", "swe-2-max", "swe-2-flash-medium"):
            card = lookup_rate_card(uid)
            self.assertEqual(card.cost_tier, "Free", uid)
            self.assertEqual(card.cost_class, "free", uid)
        for uid in (
            "swe-2-1-max-lightning",
            "swe-2-1-max-priority",
            "swe-2-flash-high-lightning",
            "swe-2-flash-medium-priority",
            "claude-opus-5-5-high",
            "gemini-4-carbon-high",
        ):
            card = lookup_rate_card(uid)
            self.assertEqual(card.cost_class, "usage", uid)
            self.assertNotEqual(card.cost_tier, "Free", uid)
        adaptive = lookup_rate_card("adaptive")
        self.assertIsNone(adaptive.cost_tier)
        self.assertEqual(adaptive.cost_class, "usage", "tier-less priced models count as billable usage")

    def test_cost_class_inheritance_in_family_fallback(self) -> None:
        self.assertEqual(lookup_rate_card("swe-2").cost_class, "free")
        self.assertEqual(lookup_rate_card("swe-2-1-ultra").cost_class, "free")
        lightning = lookup_rate_card("swe-2-1-ultra-lightning")
        self.assertEqual(lightning.cost_class, "usage", "lightning variants never inherit the free tier")
        self.assertNotEqual(lightning.cost_tier, "Free")

    def test_cost_analysis_splits_free_usage_and_unpriced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "analytics.db")
            try:
                rows = [
                    self.usage_row("r1", "swe-2-1-max", "2026-12-09", 1_000_000, 1_000_000, 10_000_000, 0),
                    self.usage_row("r2", "swe-2-1-max-lightning", "2026-12-09", 1_000_000, 1_000_000, 0, 0),
                    self.usage_row("r3", "claude-opus-5-5-high", "2026-12-09", 1_000_000, 1_000_000, 0, 1_000_000),
                    self.usage_row("r4", "compactor", "2026-12-09", 5_000_000, 1_000_000, 0, 0),
                ]
                with conn:
                    insert_rows(conn, "usage_events", rows)
                result = build_cost_analysis(conn)
            finally:
                conn.close()

        totals = result["class_totals"]
        # free: 1M in x 0.5 + 10M cr x 0.05 + 1M out x 2.5 = 0.5 + 0.5 + 2.5 = 3.5
        self.assertAlmostEqual(totals["free"]["total_cost_usd"], 3.5, places=4)
        self.assertEqual(totals["free"]["generations"], 1)
        # usage: lightning 1M in x 5 + 1M out x 25 = 30.0; opus 4 + 5 + 20 = 29.0
        self.assertAlmostEqual(totals["usage"]["total_cost_usd"], 59.0, places=4)
        self.assertEqual(totals["usage"]["generations"], 2)
        # unpriced: no cost but token/generation counts still visible
        self.assertEqual(totals["unpriced"]["total_cost_usd"], 0.0)
        self.assertEqual(totals["unpriced"]["generations"], 1)
        self.assertEqual(totals["unpriced"]["total_tokens"], 6_000_000)

        day = result["daily"][0]
        self.assertAlmostEqual(day["classes"]["free"]["total_cost_usd"], 3.5, places=4)
        self.assertAlmostEqual(day["classes"]["usage"]["total_cost_usd"], 59.0, places=4)
        self.assertEqual(day["classes"]["unpriced"]["generations"], 1)
        self.assertAlmostEqual(day["total_cost_usd"], 62.5, places=4)

        model_classes = {row["model"]: row["cost_class"] for row in result["by_model"]}
        self.assertEqual(
            model_classes,
            {"swe-2-1-max": "free", "swe-2-1-max-lightning": "usage", "claude-opus-5-5-high": "usage", "compactor": "unpriced"},
        )
        ordered_classes = [row["cost_class"] for row in result["by_model"]]
        self.assertEqual(ordered_classes, sorted(ordered_classes, key={"free": 0, "usage": 1, "unpriced": 2}.get),
                         "model rows group free first, then usage, then unpriced")
        day_model_classes = {row["model"]: row["cost_class"] for row in day["models"]}
        self.assertEqual(day_model_classes["swe-2-1-max"], "free")
        self.assertEqual(day_model_classes["compactor"], "unpriced")

    def test_costs_endpoint_includes_class_totals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_path = root / "source.db"
            source = sqlite3.connect(source_path)
            source.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, working_directory TEXT NOT NULL, model TEXT NOT NULL, title TEXT)")
            source.commit()
            source.close()

            sqlite_path = root / "analytics.db"
            conn = connect(sqlite_path)
            try:
                with conn:
                    insert_rows(conn, "usage_events", [
                        self.usage_row("r1", "swe-2-max", "2026-12-09", 1_000_000, 1_000_000, 0, 0),
                        self.usage_row("r2", "claude-sonnet-5-5-xhigh", "2026-12-09", 1_000_000, 1_000_000, 0, 0),
                    ])
            finally:
                conn.close()

            web_root = root / "web"
            web_root.mkdir()
            (web_root / "index.html").write_text("<html></html>", encoding="utf-8")
            report_path = root / "report.md"
            report_path.write_text("# report", encoding="utf-8")
            handler = make_handler(source_path, root / "logs", sqlite_path, report_path, web_root)
            server = WebUIHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, name="test-webui-costs-split", daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/api/costs"
                with urllib.request.urlopen(url, timeout=3) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                totals = payload["class_totals"]
                # swe-2-max free: 1M in x 0.5 + 1M out x 2.5 = 3.0
                self.assertAlmostEqual(totals["free"]["total_cost_usd"], 3.0, places=4)
                # sonnet: 1M in x 2 + 1M out x 10 = 12.0
                self.assertAlmostEqual(totals["usage"]["total_cost_usd"], 12.0, places=4)
                self.assertEqual(set(totals), {"free", "usage", "unpriced"})
                self.assertIn("cost_tier", payload["catalog"][0])
                free_catalog = [row for row in payload["catalog"] if row["cost_class"] == "free"]
                self.assertTrue(any(row["model_uid"] == "swe-2-max" for row in free_catalog))
                self.assertTrue(all(not row["model_uid"].endswith("lightning") for row in free_catalog))
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

    def test_cost_ui_static_elements_exist(self) -> None:
        index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('data-page="cost"', index_html)
        self.assertIn('id="page-cost"', index_html)
        self.assertIn('id="cost-class-hero"', index_html)
        self.assertIn('id="cost-daily-table"', index_html)
        self.assertIn('id="cost-rate-table"', index_html)
        self.assertIn("renderCosts", app_js)
        self.assertIn("costClassBadge", app_js)
        self.assertIn("/api/costs", app_js)


if __name__ == "__main__":
    unittest.main()
