from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from devin_token_analytics.analyze import aggregate_events, build_period_comparisons, build_period_usage, build_rate_limit_recovery
from devin_token_analytics.extract import extract_rate_limit_events, extract_usage_events
from devin_token_analytics.timeutil import parse_iso_utc
from devin_token_analytics.periods import reference_specs, shift_months_clamped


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


class ExtractionTests(unittest.TestCase):
    def make_source_db(self, path: Path) -> None:
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, working_directory TEXT NOT NULL, model TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE message_nodes (row_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, node_id INTEGER NOT NULL, created_at INTEGER NOT NULL, chat_message TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO sessions VALUES ('session-a', 'E:\\github\\project-a', '')"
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

        self.assertEqual(len(events), 2)
        self.assertEqual(stats["assistant_metric_rows"], 3)
        self.assertEqual(stats["duplicate_rows_removed"], 1)
        first = next(row for row in events if row["request_id"] == "req-a")
        self.assertEqual(first["rows_seen"], 2)
        self.assertEqual(first["project_name"], "project-a")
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
        all_row = next(row for row in rows if row["model_scope"] == "all")
        swe_row = next(row for row in rows if row["model_scope"] == "swe-2-1-max")
        self.assertAlmostEqual(all_row["hit_to_hit_minutes"], round(2200 / 60, 3))
        self.assertAlmostEqual(all_row["reset_to_second_hit_minutes"], round(1200 / 60, 3))
        self.assertEqual(all_row["window_total_tokens"], 2000)
        self.assertEqual(swe_row["window_total_tokens"], 1200)
        self.assertAlmostEqual(all_row["estimated_recovery_total_tokens_per_hour"], 6000)
        self.assertAlmostEqual(swe_row["estimated_recovery_total_tokens_per_hour"], 3600)
        self.assertAlmostEqual(all_row["smoothed_recovery_total_tokens_per_hour"], 6000)
        self.assertEqual(all_row["smoothing_pair_count"], 1)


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


if __name__ == "__main__":
    unittest.main()
