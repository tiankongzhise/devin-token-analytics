"""Generate src/devin_token_analytics/pricing_data.py from official Devin pricing sources.

Sources, in priority order per field:
  1. `devin models list --format json` (live account-level rates; input / cached
     input / output only — the CLI does not break out cache-write pricing).
  2. The pricing table embedded in https://docs.devin.ai/desktop/models (dated
     snapshot, but the only public source with cache-write rates; its cache-write
     column is the short-duration tier, e.g. Anthropic 5-minute cache writes).
  3. Pinned SWE promotional rates per project policy: swe-2 / swe-2.1 non-lightning
     variants keep the official discounted rates ($0.50 input / $2.50 output /
     $0.05 cache read per 1M) even after the promotion windows end, because those
     variants are long-term free in Devin Desktop/CLI and the discounted rate is
     the fairest standard-cost approximation.

Fusion variants are not embedded (800+ pairs); runtime pricing resolves them by
parsing the lead model out of the uid and pricing all tokens at lead rates.

Usage:
  devin models list --format json > models.json
  curl -sL https://docs.devin.ai/desktop/models -o models.html
  uv run python scripts/generate_pricing_snapshot.py --cli-json models.json --docs-html models.html

Without arguments the script tries to run `devin models list --format json`
itself and fetch the docs page with urllib.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = ROOT / "src" / "devin_token_analytics" / "pricing_data.py"

DOCS_URL = "https://docs.devin.ai/desktop/models"

# Pinned promotional rates (USD per 1M tokens) for long-term-free SWE models.
# Source: docs.devin.ai/desktop/models notes — SWE-2 promo through 2026-12-31,
# SWE-2.1 promo 2026-12-09..2027-01-30; project policy pins these rates beyond
# the promo windows. Neither variant family reports cache creation, and no
# official cache-write rate exists for them, so cache write stays 0.
SWE_DISCOUNTED_RATES = (0.50, 0.05, 0.0, 2.50)  # input, cache_read, cache_write, output
SWE_DISCOUNT_NOTE = "swe-promo-pinned"

# SWE-2 Flash standard rates. The dated docs table still carries the launch
# promotion (25% off, ended 2026-11-18), and the CLI lists flash as free on
# paid plans, so neither source yields the standard rate; the docs notes
# define it as $0.10 input / $0.50 output / $0.01 cache read / $0.125 cache
# write per 1M for the non-lightning variants.
SWE_FLASH_STANDARD_RATES = (0.10, 0.01, 0.125, 0.50)
SWE_FLASH_NOTE = "swe-flash-standard-pinned"


def _is_discounted_swe(uid: str) -> bool:
    """True for long-term-free SWE-2 / SWE-2.1 variants (not lightning, not flash)."""
    if "lightning" in uid:
        return False
    if uid.startswith("swe-2-flash"):
        return False
    if uid.startswith("swe-2-1"):
        return True
    return uid == "swe-2" or bool(re.fullmatch(r"swe-2-(medium|high|max|low|xhigh)", uid))


def parse_cli_models(path: Path | None) -> tuple[dict[str, tuple[float | None, ...]], dict[str, str], str]:
    """Parse `devin models list --format json` into rates and per-variant cost tiers.

    Free variants carry no cost_summary at all, so tier extraction must scan every
    variant rather than only the priced ones. The tier is account-catalog data:
    it reflects what the generating account's plan reports at snapshot time.
    """
    if path is not None:
        payload = path.read_text(encoding="utf-8")
    else:
        result = subprocess.run(
            ["devin", "models", "list", "--format", "json"],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = result.stdout
    data = json.loads(payload)
    rates: dict[str, tuple[float | None, ...]] = {}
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


def parse_docs_table(path: Path | None) -> tuple[dict[str, tuple[float | None, ...]], str]:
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
        with urllib.request.urlopen(request, timeout=60) as response:
            html = response.read().decode("utf-8")

    rates: dict[str, tuple[float | None, ...]] = {}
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
    return rates, "docs-2026-11-09"


def merge_rates(
    cli_rates: dict[str, tuple[float | None, ...]],
    docs_rates: dict[str, tuple[float | None, ...]],
) -> tuple[dict[str, tuple[float | None, ...]], dict[str, str]]:
    """Merge sources; CLI wins input/cache-read/output, docs supply cache-write."""
    merged: dict[str, tuple[float | None, ...]] = {}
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
        if _is_discounted_swe(uid):
            merged[uid] = SWE_DISCOUNTED_RATES
            sources[uid] = SWE_DISCOUNT_NOTE
        elif uid.startswith("swe-2-flash") and "lightning" not in uid:
            merged[uid] = SWE_FLASH_STANDARD_RATES
            sources[uid] = SWE_FLASH_NOTE
    return merged, sources


def render_module(
    rates: dict[str, tuple[float | None, ...]],
    sources: dict[str, str],
    tiers: dict[str, str],
    docs_label: str,
) -> str:
    today = date.today().isoformat()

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
        f'    "generated_on": {today!r},',
        f'    "docs_table_date": {"2026-11-09"!r},',
        f'    "cli_source": {"devin models list --format json"!r},',
        f'    "docs_source": {"https://docs.devin.ai/desktop/models"!r},',
        '    "swe_promo_note": (',
        '        "swe-2 / swe-2.1 non-lightning variants are pinned to the official discounted rates "',
        '        "($0.50 input / $2.50 output / $0.05 cache read per 1M) because they are long-term free "',
        '        "in Devin Desktop/CLI; list prices would overstate the standard-cost approximation."',
        "    ),",
        "}",
        "",
        "# uid -> (input, cache_read, cache_write, output) USD per 1M tokens",
        "MODEL_RATES: dict[str, tuple[float | None, float | None, float | None, float | None]] = {",
    ]
    for uid in sorted(rates):
        inp, crd, cw, out = rates[uid]
        lines.append(f'    {uid!r}: ({fmt(inp)}, {fmt(crd)}, {fmt(cw)}, {fmt(out)}),')
    lines += [
        "}",
        "",
        "# provenance per uid: cli+docs / cli-only / docs-only / swe-promo-pinned",
        "RATE_SOURCES: dict[str, str] = {",
    ]
    for uid in sorted(sources):
        lines.append(f"    {uid!r}: {sources[uid]!r},")
    lines += [
        "}",
        "",
        "# uid -> cost tier reported by the generating account's `devin models list`",
        "# catalog ('Free' / 'Low cost' / 'Med cost' / 'High cost'). uids absent here",
        "# had no tier in the catalog (e.g. adaptive) or are docs-only rows.",
        "MODEL_COST_TIERS: dict[str, str] = {",
    ]
    for uid in sorted(tiers):
        lines.append(f"    {uid!r}: {tiers[uid]!r},")
    lines += [
        "}",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli-json", type=Path, default=None, help="saved `devin models list --format json` output")
    parser.add_argument("--docs-html", type=Path, default=None, help="saved docs.devin.ai/desktop/models HTML")
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    args = parser.parse_args()

    cli_rates, cli_tiers, cli_label = parse_cli_models(args.cli_json)
    docs_rates, docs_label = parse_docs_table(args.docs_html)
    if len(docs_rates) < 100:
        print(
            f"error: only {len(docs_rates)} rows parsed from the docs pricing table; "
            "the embedded serialization format probably changed — refusing to write a degraded snapshot",
            file=sys.stderr,
        )
        return 1
    if len(cli_rates) < 50:
        print(
            f"error: only {len(cli_rates)} priced variants parsed from the CLI model list; "
            "refusing to write a degraded snapshot",
            file=sys.stderr,
        )
        return 1
    rates, sources = merge_rates(cli_rates, docs_rates)
    content = render_module(rates, sources, cli_tiers, docs_label)
    args.output.write_text(content, encoding="utf-8")
    print(f"wrote {args.output} with {len(rates)} model rates ({cli_label}, {docs_label})")
    missing_cw = sum(1 for r in rates.values() if r[2] is None)
    print(f"models without published cache-write rate: {missing_cw}")
    free_count = sum(1 for tier in cli_tiers.values() if tier == "Free")
    print(f"cost tiers embedded: {len(cli_tiers)} variants, {free_count} of them Free")
    return 0


if __name__ == "__main__":
    sys.exit(main())
