"""Fetch, merge, validate, and persist Devin model pricing snapshots.

The committed ``pricing_data.py`` module remains the offline baseline snapshot.
The localhost WebUI can refresh pricing at runtime and persist the same public
snapshot as a JSON override next to the local SQLite database, so source-less
PyInstaller builds do not need to modify their own embedded code.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable

DOCS_URL = "https://docs.devin.ai/desktop/models"
DOCS_TABLE_DATE = "2026-11-09"
CLI_SOURCE = "devin models list --format json"
SWE_PROMO_NOTE_PARTS = (
    "swe-2 / swe-2.1 standard-speed variants are pinned to the official discounted rates ",
    "($0.50 input / $2.50 output / $0.05 cache read per 1M) because they are long-term free ",
    "in Devin Desktop/CLI; list prices would overstate the standard-cost approximation. ",
    "lightning/fast/priority variants always use live official rates and cost tiers instead.",
)
SWE_PROMO_NOTE = "".join(SWE_PROMO_NOTE_PARTS)
SNAPSHOT_FORMAT = "devin-token-analytics-pricing-snapshot"
SNAPSHOT_JSON_VERSION = 1

RateTuple = tuple[float | None, float | None, float | None, float | None]

# Pinned promotional rates (USD per 1M tokens) for long-term-free SWE models.
# Source: docs.devin.ai/desktop/models notes — SWE-2 promo through 2026-12-31,
# SWE-2.1 promo 2026-12-09..2027-01-30; project policy pins these rates beyond
# the promo windows. The pin applies only to standard-speed variants: lightning,
# fast, and priority variants must use live official rates and cost tiers.
SWE_DISCOUNTED_RATES: RateTuple = (0.50, 0.05, 0.0, 2.50)  # input, cache_read, cache_write, output
SWE_DISCOUNT_NOTE = "swe-promo-pinned"

# SWE-2 Flash standard rates. The dated docs table still carries the launch
# promotion (25% off, ended 2026-11-18), and the CLI lists flash as free on
# paid plans, so neither source yields the standard rate; the docs notes
# define it as $0.10 input / $0.50 output / $0.01 cache read / $0.125 cache
# write per 1M for the standard-speed variants.
SWE_FLASH_STANDARD_RATES: RateTuple = (0.10, 0.01, 0.125, 0.50)
SWE_FLASH_NOTE = "swe-flash-standard-pinned"

SPEED_MARKERS = ("fast", "priority", "lightning")


class PricingSnapshotError(RuntimeError):
    """Raised when an official pricing snapshot cannot be collected or validated."""


@dataclass(frozen=True)
class PricingSnapshot:
    rates: dict[str, RateTuple]
    sources: dict[str, str]
    tiers: dict[str, str]
    generated_on: str
    docs_table_date: str = DOCS_TABLE_DATE
    cli_rate_count: int = 0
    docs_rate_count: int = 0

    def as_json_dict(self) -> dict[str, Any]:
        return {
            "format": SNAPSHOT_FORMAT,
            "version": SNAPSHOT_JSON_VERSION,
            "generated_on": self.generated_on,
            "docs_table_date": self.docs_table_date,
            "cli_rate_count": self.cli_rate_count,
            "docs_rate_count": self.docs_rate_count,
            "rates": {uid: list(rates) for uid, rates in sorted(self.rates.items())},
            "sources": dict(sorted(self.sources.items())),
            "tiers": dict(sorted(self.tiers.items())),
        }


@dataclass(frozen=True)
class GeneratedPricingSnapshot:
    snapshot: PricingSnapshot
    module_output_path: Path | None
    module_written: bool
    runtime_override_path: Path | None
    runtime_override_written: bool
    warnings: tuple[str, ...] = ()


def source_tree_pricing_data_path() -> Path | None:
    """Return the editable source-tree snapshot path when this is not a frozen build."""
    if getattr(sys, "frozen", False):
        return None
    try:
        root = Path(__file__).resolve().parents[2]
    except (IndexError, OSError):
        return None
    candidate = root / "src" / "devin_token_analytics" / "pricing_data.py"
    return candidate if candidate.is_file() else None


def embedded_pricing_snapshot() -> PricingSnapshot:
    """Build a snapshot object from the currently importable committed module."""
    from . import pricing_data

    return PricingSnapshot(
        rates={uid: _rate_tuple(rates, uid) for uid, rates in pricing_data.MODEL_RATES.items()},
        sources=dict(pricing_data.RATE_SOURCES),
        tiers=dict(pricing_data.MODEL_COST_TIERS),
        generated_on=str(pricing_data.SNAPSHOT_META.get("generated_on") or ""),
        docs_table_date=str(pricing_data.SNAPSHOT_META.get("docs_table_date") or DOCS_TABLE_DATE),
    )


def _rate_tuple(value: Iterable[Any], uid: str = "") -> RateTuple:
    items = list(value)
    if len(items) != 4:
        raise PricingSnapshotError(f"invalid rate tuple length for {uid or '<unknown>'}: {len(items)}")
    result: list[float | None] = []
    for item in items:
        if item is None:
            result.append(None)
        elif isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) or item < 0:
            raise PricingSnapshotError(f"invalid rate value for {uid or '<unknown>'}: {item!r}")
        else:
            result.append(float(item))
    return (result[0], result[1], result[2], result[3])


def _has_speed_marker(uid: str) -> bool:
    return any(marker in uid for marker in SPEED_MARKERS)


def _uid_in_family(uid: str, stem: str) -> bool:
    return uid == stem or uid.startswith(stem + "-")


def is_discounted_swe(uid: str) -> bool:
    """True for long-term-free standard-speed SWE-2 / SWE-2.1 variants."""
    if _has_speed_marker(uid) or _uid_in_family(uid, "swe-2-flash"):
        return False
    if _uid_in_family(uid, "swe-2-1"):
        return True
    return uid == "swe-2" or bool(re.fullmatch(r"swe-2-(medium|high|max|low|xhigh)", uid))


def is_standard_flash(uid: str) -> bool:
    """True for standard-speed SWE-2 Flash variants eligible for the pinned standard rate."""
    return _uid_in_family(uid, "swe-2-flash") and not _has_speed_marker(uid)


def parse_cli_models(path: Path | None) -> tuple[dict[str, RateTuple], dict[str, str], str]:
    """Parse `devin models list --format json` into rates and per-variant cost tiers.

    Free variants carry no cost_summary at all, so tier extraction scans every
    variant rather than only the priced ones. The tier is account-catalog data:
    it reflects what the generating account's plan reports at snapshot time.
    """
    if path is not None:
        payload = path.read_text(encoding="utf-8")
    else:
        try:
            result = subprocess.run(
                ["devin", "models", "list", "--format", "json"],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
        except FileNotFoundError as exc:
            raise PricingSnapshotError("devin CLI not found on PATH; cannot run `devin models list --format json`") from exc
        except subprocess.TimeoutExpired as exc:
            raise PricingSnapshotError("devin models list timed out after 90 seconds") from exc
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip().replace("\n", " ")[:500]
            detail = f": {stderr}" if stderr else ""
            raise PricingSnapshotError(f"devin models list failed with exit code {exc.returncode}{detail}") from exc
        payload = result.stdout
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise PricingSnapshotError(f"devin models list did not return valid JSON: {exc}") from exc

    rates: dict[str, RateTuple] = {}
    tiers: dict[str, str] = {}
    for family in data.get("families", []):
        for variant in family.get("variants", []):
            uid = variant.get("model_uid") or ""
            if not uid or uid.startswith("fusion-"):
                continue
            tier = variant.get("cost_tier")
            if tier:
                tiers[uid] = str(tier)
            summary = variant.get("cost_summary") or ""
            if not summary:
                continue

            def grab(label: str) -> float | None:
                match = re.search(rf"\$([0-9.]+) / 1M {label}", summary)
                return float(match.group(1)) if match else None

            inp = grab("Input")
            cached = grab("Cached input")
            out = grab("Output")
            if inp is None and cached is None and out is None:
                continue
            rates[uid] = (inp, cached, None, out)
    return rates, tiers, "cli-live"


def parse_docs_table(path: Path | None) -> tuple[dict[str, RateTuple], str]:
    """Parse the pricing table embedded in the docs.devin.ai models page HTML.

    The embedded rows carry both tiers; TEAMS_TIER_DEVIN_ENTERPRISE is used because
    the self-serve tier zeroes the long-term-free SWE rows, while non-SWE rates are
    identical across tiers. The cache-write column is the short-duration tier
    (e.g. Anthropic 5-minute cache writes at 1.25x input).
    """
    if path is not None:
        html = path.read_text(encoding="utf-8")
    else:
        request = urllib.request.Request(DOCS_URL, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                html = response.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise PricingSnapshotError(f"failed to fetch {DOCS_URL}: {exc}") from exc

    rates: dict[str, RateTuple] = {}
    for chunk in html.split('{\\"tier\\"')[1:]:
        end = chunk.find("}")
        body = chunk[:end]

        def grab_str(key: str) -> str | None:
            match = re.search(r'\\"' + key + r'\\":`([^`]*)`', body)
            return match.group(1) if match else None

        def grab_num(key: str) -> float | None:
            match = re.search(r'\\"' + key + r'\\":([0-9.]+)', body)
            return float(match.group(1)) if match else None

        tier_match = re.match(r":`([^`]+)`", body)
        tier = tier_match.group(1) if tier_match else None
        uid = grab_str("model_uid")
        if not uid or tier != "TEAMS_TIER_DEVIN_ENTERPRISE" or uid.startswith("fusion-"):
            continue
        inp = grab_num("input_cost_per_million_usd")
        out = grab_num("output_cost_per_million_usd")
        cache_write = grab_num("cache_write_cost_per_million_usd")
        cache_read = grab_num("cache_read_cost_per_million_usd")
        rates[uid] = (inp, cache_read, cache_write, out)
    return rates, f"docs-{DOCS_TABLE_DATE}"


def merge_rates(
    cli_rates: dict[str, RateTuple],
    docs_rates: dict[str, RateTuple],
) -> tuple[dict[str, RateTuple], dict[str, str]]:
    """Merge sources; CLI wins input/cache-read/output, docs supply cache-write."""
    merged: dict[str, RateTuple] = {}
    sources: dict[str, str] = {}
    for uid in sorted(set(cli_rates) | set(docs_rates)):
        cli = cli_rates.get(uid)
        docs = docs_rates.get(uid)
        if cli and docs:
            inp = cli[0] if cli[0] is not None else docs[0]
            crd = cli[1] if cli[1] is not None else docs[1]
            out = cli[3] if cli[3] is not None else docs[3]
            cw = docs[2]
            sources[uid] = "cli+docs"
        elif cli:
            inp, crd, cw, out = cli[0], cli[1], None, cli[3]
            sources[uid] = "cli-only"
        else:
            inp, crd, cw, out = docs
            sources[uid] = "docs-only"
        merged[uid] = (inp, crd, cw, out)

    for uid in sorted(merged):
        if is_discounted_swe(uid):
            merged[uid] = SWE_DISCOUNTED_RATES
            sources[uid] = SWE_DISCOUNT_NOTE
        elif is_standard_flash(uid):
            merged[uid] = SWE_FLASH_STANDARD_RATES
            sources[uid] = SWE_FLASH_NOTE
    return merged, sources


def validate_snapshot(snapshot: PricingSnapshot) -> None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", snapshot.generated_on):
        raise PricingSnapshotError(f"invalid pricing snapshot generated_on date: {snapshot.generated_on!r}")
    try:
        date.fromisoformat(snapshot.generated_on)
    except ValueError as exc:
        raise PricingSnapshotError(f"invalid pricing snapshot generated_on date: {snapshot.generated_on!r}") from exc
    if len(snapshot.rates) < 100:
        raise PricingSnapshotError(
            f"only {len(snapshot.rates)} merged pricing rows; refusing to write a degraded snapshot"
        )
    for uid, rates in snapshot.rates.items():
        _rate_tuple(rates, uid)
        if uid.startswith("fusion-"):
            raise PricingSnapshotError(f"fusion uid must not be embedded in the pricing snapshot: {uid}")
        if uid not in snapshot.sources:
            raise PricingSnapshotError(f"missing rate provenance for {uid}")
        source = snapshot.sources[uid]
        if is_discounted_swe(uid):
            if rates != SWE_DISCOUNTED_RATES or source != SWE_DISCOUNT_NOTE:
                raise PricingSnapshotError(f"standard-speed SWE discount pin broken for {uid}")
        elif is_standard_flash(uid):
            if rates != SWE_FLASH_STANDARD_RATES or source != SWE_FLASH_NOTE:
                raise PricingSnapshotError(f"SWE Flash standard-rate pin broken for {uid}")
        elif uid.startswith("swe-") and source in {SWE_DISCOUNT_NOTE, SWE_FLASH_NOTE}:
            raise PricingSnapshotError(f"speed/priority SWE variant incorrectly uses a pinned free-model rate: {uid}")


def collect_pricing_snapshot(cli_json: Path | None = None, docs_html: Path | None = None) -> PricingSnapshot:
    cli_rates, cli_tiers, _cli_label = parse_cli_models(cli_json)
    docs_rates, _docs_label = parse_docs_table(docs_html)
    if len(docs_rates) < 100:
        raise PricingSnapshotError(
            f"only {len(docs_rates)} rows parsed from the docs pricing table; "
            "the embedded serialization format probably changed"
        )
    if len(cli_rates) < 50:
        raise PricingSnapshotError(
            f"only {len(cli_rates)} priced variants parsed from the CLI model list"
        )
    rates, sources = merge_rates(cli_rates, docs_rates)
    snapshot = PricingSnapshot(
        rates=rates,
        sources=sources,
        tiers=cli_tiers,
        generated_on=date.today().isoformat(),
        docs_table_date=DOCS_TABLE_DATE,
        cli_rate_count=len(cli_rates),
        docs_rate_count=len(docs_rates),
    )
    validate_snapshot(snapshot)
    return snapshot


def render_module(snapshot: PricingSnapshot) -> str:
    def fmt(value: float | None) -> str:
        return "None" if value is None else repr(round(float(value), 6))

    lines = [
        '"""Generated Devin model pricing snapshot — do not edit by hand.',
        "",
        "Regenerate with scripts/generate_pricing_snapshot.py (see module docstring",
        "there for sources and merge rules). Rates are USD per 1M tokens in the",
        "order (input, cache_read, cache_write, output); None means no published",
        "rate for that component. Cache-write rates are the short-duration tier",
        "(e.g. Anthropic 5-minute writes). Fusion variants are intentionally",
        "absent: runtime pricing parses the lead model out of the fusion uid.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "SNAPSHOT_META = {",
        f'    "generated_on": {snapshot.generated_on!r},',
        f'    "docs_table_date": {snapshot.docs_table_date!r},',
        f'    "cli_source": {CLI_SOURCE!r},',
        f'    "docs_source": {DOCS_URL!r},',
        '    "swe_promo_note": (',
        *[f"        {part!r}" for part in SWE_PROMO_NOTE_PARTS],
        "    ),",
        "}",
        "",
        "# uid -> (input, cache_read, cache_write, output) USD per 1M tokens",
        "MODEL_RATES: dict[str, tuple[float | None, float | None, float | None, float | None]] = {",
    ]
    for uid in sorted(snapshot.rates):
        inp, crd, cw, out = snapshot.rates[uid]
        lines.append(f'    {uid!r}: ({fmt(inp)}, {fmt(crd)}, {fmt(cw)}, {fmt(out)}),')
    lines += [
        "}",
        "",
        "# provenance per uid: cli+docs / cli-only / docs-only / swe-promo-pinned / swe-flash-standard-pinned",
        "RATE_SOURCES: dict[str, str] = {",
    ]
    for uid in sorted(snapshot.sources):
        lines.append(f"    {uid!r}: {snapshot.sources[uid]!r},")
    lines += [
        "}",
        "",
        "# uid -> cost tier reported by the generating account's `devin models list`",
        "# catalog ('Free' / 'Low cost' / 'Med cost' / 'High cost'). uids absent here",
        "# had no tier in the catalog (e.g. adaptive) or are docs-only rows.",
        "MODEL_COST_TIERS: dict[str, str] = {",
    ]
    for uid in sorted(snapshot.tiers):
        lines.append(f"    {uid!r}: {snapshot.tiers[uid]!r},")
    lines += [
        "}",
        "",
    ]
    return "\n".join(lines)


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name = None
    try:
        existing_mode = path.stat().st_mode & 0o777 if path.exists() else None
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary_name = stream.name
            stream.write(content)
        if existing_mode is not None:
            os.chmod(temporary_name, existing_mode)
        Path(temporary_name).replace(path)
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink(missing_ok=True)
            except OSError:
                pass


def write_snapshot_module(snapshot: PricingSnapshot, path: Path) -> None:
    validate_snapshot(snapshot)
    _write_text_atomic(path, render_module(snapshot))


def write_snapshot_json(snapshot: PricingSnapshot, path: Path) -> None:
    validate_snapshot(snapshot)
    _write_text_atomic(path, json.dumps(snapshot.as_json_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def read_snapshot_json(path: Path) -> PricingSnapshot:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PricingSnapshotError(f"invalid pricing snapshot override {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("format") != SNAPSHOT_FORMAT:
        raise PricingSnapshotError(f"invalid pricing snapshot override format: {path}")
    if payload.get("version") != SNAPSHOT_JSON_VERSION:
        raise PricingSnapshotError(f"unsupported pricing snapshot override version: {payload.get('version')}")
    try:
        rates_payload = payload["rates"]
        sources_payload = payload["sources"]
        tiers_payload = payload["tiers"]
        if not all(isinstance(value, dict) for value in (rates_payload, sources_payload, tiers_payload)):
            raise TypeError("rates/sources/tiers must be objects")
        snapshot = PricingSnapshot(
            rates={str(uid): _rate_tuple(rates, str(uid)) for uid, rates in rates_payload.items()},
            sources={str(uid): str(source) for uid, source in sources_payload.items()},
            tiers={str(uid): str(tier) for uid, tier in tiers_payload.items()},
            generated_on=str(payload.get("generated_on") or ""),
            docs_table_date=str(payload.get("docs_table_date") or DOCS_TABLE_DATE),
            cli_rate_count=int(payload.get("cli_rate_count") or 0),
            docs_rate_count=int(payload.get("docs_rate_count") or 0),
        )
    except (TypeError, ValueError) as exc:
        raise PricingSnapshotError(f"invalid pricing snapshot override payload {path}: {exc}") from exc
    validate_snapshot(snapshot)
    return snapshot


def generate_pricing_snapshot(
    module_output_path: Path | None = None,
    runtime_override_path: Path | None = None,
    cli_json: Path | None = None,
    docs_html: Path | None = None,
    module_required: bool = True,
) -> GeneratedPricingSnapshot:
    """Collect official pricing and atomically write requested snapshot artifacts."""
    snapshot = collect_pricing_snapshot(cli_json=cli_json, docs_html=docs_html)
    warnings: list[str] = []

    runtime_written = False
    if runtime_override_path is not None:
        try:
            write_snapshot_json(snapshot, runtime_override_path)
            runtime_written = True
        except OSError as exc:
            raise PricingSnapshotError(f"failed to write runtime pricing override {runtime_override_path}: {exc}") from exc

    module_written = False
    if module_output_path is not None:
        try:
            write_snapshot_module(snapshot, module_output_path)
            module_written = True
        except OSError as exc:
            if module_required:
                raise PricingSnapshotError(f"failed to write pricing module {module_output_path}: {exc}") from exc
            warnings.append(f"source snapshot was not updated: {exc}")

    return GeneratedPricingSnapshot(
        snapshot=snapshot,
        module_output_path=module_output_path,
        module_written=module_written,
        runtime_override_path=runtime_override_path,
        runtime_override_written=runtime_written,
        warnings=tuple(warnings),
    )


def _rate_list(value: RateTuple) -> list[float | None]:
    return list(value)


def diff_snapshots(before: PricingSnapshot, after: PricingSnapshot, limit: int = 50) -> dict[str, Any]:
    """Produce a JSON-safe audit of additions and old-model pricing corrections."""
    before_uids = set(before.rates)
    after_uids = set(after.rates)
    common = before_uids & after_uids
    added = sorted(after_uids - before_uids)
    removed = sorted(before_uids - after_uids)

    rate_changes = []
    tier_changes = []
    source_changes = []
    for uid in sorted(common):
        if before.rates[uid] != after.rates[uid]:
            rate_changes.append(
                {
                    "model_uid": uid,
                    "before": _rate_list(before.rates[uid]),
                    "after": _rate_list(after.rates[uid]),
                    "before_source": before.sources.get(uid),
                    "after_source": after.sources.get(uid),
                }
            )
        if before.tiers.get(uid) != after.tiers.get(uid):
            tier_changes.append(
                {"model_uid": uid, "before": before.tiers.get(uid), "after": after.tiers.get(uid)}
            )
        if before.sources.get(uid) != after.sources.get(uid):
            source_changes.append(
                {"model_uid": uid, "before": before.sources.get(uid), "after": after.sources.get(uid)}
            )

    total_items = len(added) + len(removed) + len(rate_changes) + len(tier_changes) + len(source_changes)
    return {
        "old_model_count": len(common),
        "unchanged_old_rate_count": len(common) - len(rate_changes),
        "added_count": len(added),
        "removed_count": len(removed),
        "rate_change_count": len(rate_changes),
        "tier_change_count": len(tier_changes),
        "source_change_count": len(source_changes),
        "truncated": total_items > limit,
        "added_models": [
            {
                "model_uid": uid,
                "rates": _rate_list(after.rates[uid]),
                "source": after.sources.get(uid),
                "cost_tier": after.tiers.get(uid),
            }
            for uid in added[:limit]
        ],
        "removed_models": removed[:limit],
        "rate_changes": rate_changes[:limit],
        "tier_changes": tier_changes[:limit],
        "source_changes": source_changes[:limit],
    }


def build_arg_parser(default_output: Path) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli-json", type=Path, default=None, help="saved `devin models list --format json` output")
    parser.add_argument("--docs-html", type=Path, default=None, help="saved docs.devin.ai/desktop/models HTML")
    parser.add_argument("--output", type=Path, default=default_output)
    parser.add_argument("--runtime-override-json", type=Path, default=None, help="optional JSON runtime override output")
    return parser


def print_generation_summary(result: GeneratedPricingSnapshot) -> None:
    snapshot = result.snapshot
    if result.module_output_path is not None:
        print(
            f"wrote {result.module_output_path} with {len(snapshot.rates)} model rates "
            f"(cli-live, docs-{snapshot.docs_table_date})"
        )
    if result.runtime_override_path is not None:
        print(f"wrote runtime override {result.runtime_override_path}")
    missing_cw = sum(1 for rates in snapshot.rates.values() if rates[2] is None)
    print(f"models without published cache-write rate: {missing_cw}")
    free_count = sum(1 for tier in snapshot.tiers.values() if tier == "Free")
    print(f"cost tiers embedded: {len(snapshot.tiers)} variants, {free_count} of them Free")
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
