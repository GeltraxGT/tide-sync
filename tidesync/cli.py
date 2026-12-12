"""CLI for Tide Sync (slice B): ``bin/tide demo|bench|sim``.

Exit codes: 0 ok, 2 usage error / unknown scenario, 1 runtime error
(including the core slice not being present yet). All numbers printed are
from the synthetic simulation in :mod:`tidesync.sim` and are labelled so.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from tidesync import sim

_REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_PATH = _REPO_ROOT / "bench" / "results.json"


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse would sys.exit(2); return instead
        raise _UsageError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="tide", description="Tide Sync simulation CLI (synthetic).")
    sub = parser.add_subparsers(dest="command")
    for name, help_text in (
        ("demo", "small readable synthetic run (satellite scenario)"),
        ("bench", "run all scenarios, write + print bench/results.json"),
        ("sim", "print one scenario summary"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--scenario", default=None,
                       help=f"one of: {', '.join(sim.SCENARIO_NAMES)}")
        p.add_argument("--seed", type=int, default=42)
    return parser


def _fmt(value, suffix=""):
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:,.3f}{suffix}"
    return f"{value:,}{suffix}"


def _print_scenario(name: str, runs: dict, seed: int = 42) -> None:
    scenario = sim.build_scenario(name, seed=seed)
    print(f"scenario: {name} (synthetic contact pattern, seeded)")
    print(f"  {scenario.description}")
    print(f"  path: {' -> '.join(scenario.path)}")
    for who in ("tide", "naive"):
        m = runs[who].metrics()
        print(
            f"  {who:5s} sent={m['sent']} delivered={m['delivered']} "
            f"({m['delivery_rate']:.1%}) "
            f"mean_latency={_fmt(m['mean_latency_s'], 's')} "
            f"p95_latency={_fmt(m['p95_latency_s'], 's')} "
            f"total_bytes={_fmt(m['total_bytes'])} "
            f"bytes/delivered={_fmt(m['bytes_per_delivered'])} "
            f"expired_undelivered={m['expired_undelivered']}"
        )


def main(argv=None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except _UsageError as exc:
        print(f"usage error: {exc}", file=sys.stderr)
        parser.print_usage(sys.stderr)
        return 2
    except SystemExit as exc:  # --help
        return int(exc.code or 0)

    if args.command is None:
        parser.print_usage(sys.stderr)
        return 2
    if args.scenario is not None and args.scenario not in sim.SCENARIO_NAMES:
        print(
            f"unknown scenario {args.scenario!r}; "
            f"choose one of: {', '.join(sim.SCENARIO_NAMES)}",
            file=sys.stderr,
        )
        return 2

    try:
        if args.command == "demo":
            name = args.scenario or "satellite"
            print("Tide Sync demo — simulation, synthetic contact patterns.")
            print("tide = store-carry-forward + custody + priority-by-expiry;")
            print("naive = relays do not store, one overlapping-window attempt.")
            _print_scenario(name, sim.run_scenario(name, seed=args.seed), seed=args.seed)
        elif args.command == "sim":
            name = args.scenario or "satellite"
            _print_scenario(name, sim.run_scenario(name, seed=args.seed), seed=args.seed)
        elif args.command == "bench":
            results = sim.build_results(seed=args.seed)
            RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
            RESULTS_PATH.write_text(json.dumps(results, indent=2) + "\n")
            print("Tide Sync benchmark — simulation, synthetic contact patterns.")
            for name in sim.SCENARIO_NAMES:
                _print_scenario(name, sim.run_scenario(name, seed=args.seed), seed=args.seed)
            print(f"wrote {RESULTS_PATH}")
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary, report as error
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
