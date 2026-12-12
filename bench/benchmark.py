#!/usr/bin/env python3
"""Tide Sync benchmark: all synthetic scenarios x {tide, naive}.

Writes ``bench/results.json`` in the contracted schema
``{seed, synthetic: true, generated_by, scenarios: {name: {tide, naive}}}``
and prints a summary. Contact patterns and workloads are synthetic and
seeded (default seed 42); see ``tidesync/sim.py`` for assumptions.

Requires the core slice (tidesync.bundle/node/tide) for the tide
contender; exits 1 with a clear message if it is not present yet, rather
than writing numbers that did not come from the real core.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tidesync import sim  # noqa: E402

RESULTS_PATH = Path(__file__).resolve().parent / "results.json"


def build_results(seed: int = 42) -> dict:
    return sim.build_results(seed=seed)


def write_results(seed: int = 42, path: Path = RESULTS_PATH) -> dict:
    results = build_results(seed=seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2) + "\n")
    return results


def main(argv=None) -> int:
    seed = 42
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--seed"] and len(args) == 2:
        try:
            seed = int(args[1])
        except ValueError:
            print(f"usage error: --seed needs an integer, got {args[1]!r}",
                  file=sys.stderr)
            return 2
    elif args:
        print("usage: benchmark.py [--seed N]", file=sys.stderr)
        return 2

    try:
        results = write_results(seed=seed)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print("Tide Sync benchmark — simulation, synthetic contact patterns, "
          f"seed={seed}.")
    for name, contenders in results["scenarios"].items():
        for who in ("tide", "naive"):
            m = contenders[who]
            print(
                f"{name:9s} {who:5s} delivered {m['delivered']}/{m['sent']} "
                f"({m['delivery_rate']:.1%}) "
                f"mean_latency_s={m['mean_latency_s']} "
                f"p95_latency_s={m['p95_latency_s']} "
                f"total_bytes={m['total_bytes']} "
                f"bytes_per_delivered={m['bytes_per_delivered']} "
                f"expired_undelivered={m['expired_undelivered']}"
            )
    print(f"wrote {RESULTS_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
