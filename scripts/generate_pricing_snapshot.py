"""Generate src/devin_token_analytics/pricing_data.py from official Devin pricing sources.

Sources, in priority order per field:
  1. `devin models list --format json` (live account-level rates; input / cached
     input / output only — the CLI does not break out cache-write pricing).
  2. The pricing table embedded in https://docs.devin.ai/desktop/models (dated
     snapshot, but the only public source with cache-write rates; its cache-write
     column is the short-duration tier, e.g. Anthropic 5-minute cache writes).
  3. Pinned SWE promotional/standard rates per project policy. The pins apply
     only to standard-speed variants; lightning/fast/priority variants use live
     official rates and cost tiers.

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

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from devin_token_analytics.pricing_snapshot import (  # noqa: E402
    PricingSnapshotError,
    build_arg_parser,
    generate_pricing_snapshot,
    print_generation_summary,
)

OUTPUT_PATH = ROOT / "src" / "devin_token_analytics" / "pricing_data.py"


def main() -> int:
    args = build_arg_parser(OUTPUT_PATH).parse_args()
    try:
        result = generate_pricing_snapshot(
            module_output_path=args.output,
            runtime_override_path=args.runtime_override_json,
            cli_json=args.cli_json,
            docs_html=args.docs_html,
            module_required=True,
        )
    except PricingSnapshotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print_generation_summary(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
