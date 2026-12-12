"""Deterministic simulation + benchmark for Tide Sync (slice B).

Simulation only. Every contact pattern and workload in this module is
*synthetic*: invented periodic windows and seeded random bundles, labelled
synthetic in results and CLI output. Nothing here is measured from a real
satellite, rural link, or ship.

Contenders (identical bundles, identical windows, identical expiry):

- ``tide``: store-carry-forward. Bundles are held by whichever node has
  custody, planned into each tide window with the core
  ``plan_transfers`` (priority-by-expiry, destination-first), and custody
  moves only through ``Node.transfer_to`` (explicit acceptance).
- ``naive``: relays do not store. A bundle must traverse every hop inside
  overlapping windows in a single attempt, starting when the first-hop
  window is open; if a later hop's window is closed, full, or the bundle
  expires in transit, the attempt fails, the bytes already transmitted on
  the hops it did traverse are counted, and the source retries at the next
  first-hop window until expiry. The naive source uses the same
  priority-by-expiry queue order as tide; its only handicap is no storage
  (plus, for the ship, physics: a ferry cannot be at both ports at once,
  so no overlapping-window attempt can ever succeed there).

Modelling assumptions (stated so the numbers can be judged):

- Windows are processed cycle by cycle, hops in path order within a cycle.
  A bundle arriving at a relay mid-window may still be forwarded in that
  same window if it is still open, capacity remains, and the transfer
  completes before the window closes and before the bundle expires.
- Within a window, transfers are sequential on one channel in planned
  order; a transfer starts no earlier than the window opening, the
  previous transfer's completion, and the bundle's arrival/creation time.
- Tide never transmits a bundle that would complete at/after its expiry
  (the plan knows the expiry); a custody refusal transmits no payload
  bytes (the offer is refused before sending). Naive attempts are counted
  hop by hop as transmitted, including a hop that completes after expiry.
- Node storage capacity is generous (total offered load); the constrained
  resource under study is window capacity, so priority-by-expiry matters.
- Workloads mix urgent small/short-expiry, normal, and bulk
  large/long-expiry bundles, offered at roughly 1.1x window capacity
  during the creation span, so some bulk expires even under tide.
- A bundle planned into a window but skipped because it arrived too late
  to finish in-window/before expiry does not trigger a re-plan of that
  window (conservative for tide). Honest, not rigged:
  naive wins nothing by construction except where windows genuinely
  overlap enough for it to deliver too.

Core dependency: this module codes against CONTRACT.md (slice A:
``tidesync.bundle`` / ``tidesync.node`` / ``tidesync.tide``). If the core
is not present yet, importing this module still works, the pure scenario /
naive / metrics code runs, and ``run_tide`` raises ``RuntimeError`` unless
a core namespace is injected (tests inject small fake doubles; the
coordinator integration run uses the real core).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from types import SimpleNamespace

# Contracted in tidesync.bundle; fallback so the pure code (and naive
# byte accounting) works before slice A lands. When the real core is
# present its HEADER_BYTES wins, keeping both contenders consistent.
HEADER_BYTES_FALLBACK = 64

PRIORITY_NAMES = ("BULK", "NORMAL", "URGENT")  # index == Priority value


def _load_core():
    """Import slice A's core, or return (None, error) if not merged yet."""
    try:
        from tidesync.bundle import HEADER_BYTES, Bundle, Priority
        from tidesync.node import Node
        from tidesync.tide import ContactPlan, TideWindow, plan_transfers
    except ImportError as exc:  # core slice not present (yet)
        return None, exc
    return SimpleNamespace(
        Bundle=Bundle,
        Priority=Priority,
        Node=Node,
        TideWindow=TideWindow,
        ContactPlan=ContactPlan,
        plan_transfers=plan_transfers,
        HEADER_BYTES=HEADER_BYTES,
    ), None


CORE, CORE_IMPORT_ERROR = _load_core()
HAS_CORE = CORE is not None


def header_bytes(core=None) -> int:
    core = core if core is not None else CORE
    return int(core.HEADER_BYTES) if core is not None else HEADER_BYTES_FALLBACK


# --------------------------------------------------------------------------
# Pure scenario description (no core needed)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class BundleSpec:
    """One synthetic bundle, contender-independent."""

    bundle_id: str
    source: str
    destination: str
    payload_len: int
    created_at: float
    expires_at: float
    priority: int  # 0=BULK, 1=NORMAL, 2=URGENT (contract Priority values)

    @property
    def priority_name(self) -> str:
        return PRIORITY_NAMES[self.priority]

    def size(self, header: int) -> int:
        return self.payload_len + header

    def queue_key(self) -> tuple:
        # Same order as contracted queue_key: urgent first, then expiry.
        return (-self.priority, self.expires_at, self.created_at, self.bundle_id)


@dataclass(frozen=True)
class WindowSpec:
    """One synthetic contact window between neighbouring nodes."""

    peer_a: str
    peer_b: str
    start: float
    end: float
    rate_bps: float  # bytes per second
    hop_index: int
    cycle: int

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def capacity_bytes(self) -> float:
        return self.duration * self.rate_bps

    def is_open(self, now: float) -> bool:
        return self.start <= now < self.end


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    path: tuple  # node ids, source first, destination last
    windows: tuple  # tuple[WindowSpec, ...]
    bundles: tuple  # tuple[BundleSpec, ...]
    horizon: float  # simulation end (seconds); accounting is at horizon
    seed: int
    synthetic: bool = True

    @property
    def source(self) -> str:
        return self.path[0]

    @property
    def destination(self) -> str:
        return self.path[-1]

    def hop_windows(self, hop_index: int) -> list:
        return sorted(
            (w for w in self.windows if w.hop_index == hop_index),
            key=lambda w: w.cycle,
        )


@dataclass
class Delivery:
    bundle_id: str
    delivered_at: float
    latency_s: float


@dataclass
class RunResult:
    scenario: str
    contender: str
    sent: int
    deliveries: list = field(default_factory=list)  # list[Delivery]
    total_bytes: int = 0
    expired_undelivered: int = 0
    inflight_at_horizon: int = 0
    attempts: int = 0  # naive attempts / tide successful transfers

    @property
    def delivered(self) -> int:
        return len(self.deliveries)

    def metrics(self) -> dict:
        """Contracted metrics dict (exactly the results.json keys)."""
        lat = sorted(d.latency_s for d in self.deliveries)
        delivered = len(lat)
        return {
            "sent": self.sent,
            "delivered": delivered,
            "delivery_rate": round(delivered / self.sent, 6) if self.sent else 0.0,
            "mean_latency_s": round(sum(lat) / delivered, 3) if delivered else None,
            "p95_latency_s": round(_percentile95(lat), 3) if delivered else None,
            "total_bytes": self.total_bytes,
            "bytes_per_delivered": (
                round(self.total_bytes / delivered, 3) if delivered else None
            ),
            "expired_undelivered": self.expired_undelivered,
        }


def _percentile95(sorted_values: list) -> float:
    """Nearest-rank p95 of a non-empty sorted list."""
    rank = math.ceil(0.95 * len(sorted_values))
    return sorted_values[max(0, rank - 1)]


def _account(result: RunResult, scenario: Scenario) -> RunResult:
    """Fill expired/inflight so delivered+expired+inflight == sent."""
    delivered_ids = {d.bundle_id for d in result.deliveries}
    expired = inflight = 0
    for spec in scenario.bundles:
        if spec.bundle_id in delivered_ids:
            continue
        if spec.expires_at <= scenario.horizon:
            expired += 1
        else:
            inflight += 1
    result.expired_undelivered = expired
    result.inflight_at_horizon = inflight
    return result


# --------------------------------------------------------------------------
# Synthetic scenarios
# --------------------------------------------------------------------------
#
# Common shape: periodic windows per hop. ``phases``/``durations`` are per
# hop, seconds into each period. Downstream phases are earlier than
# upstream ones for satellite/rural, so windows genuinely overlap and the
# naive contender can sometimes traverse in one attempt; its losses come
# from capacity exhaustion on later hops (wasted upstream bytes) and from
# queueing past expiry, not from a rigged zero-overlap pattern. The ship
# ferry's two windows can never overlap (one physical node), so naive
# delivers nothing there by physics, and wastes a port-A transmission on
# every retry.


@dataclass(frozen=True)
class _Config:
    name: str
    description: str
    path: tuple
    period: float
    phases: tuple  # per hop
    durations: tuple  # per hop
    rate_bps: float
    cycles: int  # horizon = cycles * period
    creation_cycles: float  # bundles created uniformly in this span
    bundle_count: int
    # priority -> (weight, payload range bytes, expiry range seconds)
    mix: tuple


_DAY = 86400.0
_CONFIGS = (
    _Config(
        name="satellite",
        description=(
            "Synthetic satellite relay chain shore-a -> relay-1 -> relay-2 "
            "-> shore-b; neighbour windows every 5400 s, 600 s open, "
            "phase-offset 120 s earlier per downstream hop."
        ),
        path=("shore-a", "relay-1", "relay-2", "shore-b"),
        period=5400.0,
        phases=(240.0, 120.0, 0.0),
        durations=(600.0, 600.0, 600.0),
        rate_bps=4000.0,  # 2.4 MB per window per hop
        cycles=64,
        creation_cycles=36.0,
        bundle_count=300,
        mix=(
            (0.45, (200_000, 900_000), (12 * 5400.0, 24 * 5400.0)),  # BULK
            (0.35, (50_000, 300_000), (4 * 5400.0, 10 * 5400.0)),  # NORMAL
            (0.20, (5_000, 50_000), (1.5 * 5400.0, 3 * 5400.0)),  # URGENT
        ),
    ),
    _Config(
        name="rural",
        description=(
            "Synthetic rural link village -> relay -> town; one 3600 s "
            "window per 86400 s day per hop, downstream phase 1800 s "
            "earlier so the two windows overlap for 1800 s."
        ),
        path=("village", "relay", "town"),
        period=_DAY,
        phases=(1800.0, 0.0),
        durations=(3600.0, 3600.0),
        rate_bps=800.0,  # 2.88 MB per window per hop
        cycles=18,
        creation_cycles=10.0,
        bundle_count=75,
        mix=(
            (0.45, (300_000, 1_200_000), (4 * _DAY, 8 * _DAY)),  # BULK
            (0.35, (50_000, 300_000), (2 * _DAY, 4 * _DAY)),  # NORMAL
            (0.20, (5_000, 50_000), (1.0 * _DAY, 2.0 * _DAY)),  # URGENT
        ),
    ),
    _Config(
        name="ship",
        description=(
            "Synthetic ship ferry port-a -> ferry -> port-b; the ferry is "
            "at port A for 7200 s, sails, and is at port B 43200 s into "
            "each 86400 s cycle for 7200 s, physically carrying bundles."
        ),
        path=("port-a", "ferry", "port-b"),
        period=_DAY,
        phases=(0.0, 43200.0),
        durations=(7200.0, 7200.0),
        rate_bps=1000.0,  # 7.2 MB per port window
        cycles=15,
        creation_cycles=7.0,
        bundle_count=110,
        mix=(
            (0.45, (300_000, 1_500_000), (4 * _DAY, 7 * _DAY)),  # BULK
            (0.35, (50_000, 300_000), (2 * _DAY, 5 * _DAY)),  # NORMAL
            (0.20, (5_000, 50_000), (1.0 * _DAY, 2.5 * _DAY)),  # URGENT
        ),
    ),
)

SCENARIO_NAMES = tuple(c.name for c in _CONFIGS)


def build_scenario(name: str, seed: int = 42) -> Scenario:
    """Build one synthetic scenario deterministically from ``seed``."""
    index = SCENARIO_NAMES.index(name)  # ValueError on unknown name
    cfg = _CONFIGS[index]
    rng = random.Random(seed * 1009 + index)

    windows = []
    for cycle in range(cfg.cycles):
        for hop in range(len(cfg.path) - 1):
            start = cycle * cfg.period + cfg.phases[hop]
            windows.append(
                WindowSpec(
                    peer_a=cfg.path[hop],
                    peer_b=cfg.path[hop + 1],
                    start=start,
                    end=start + cfg.durations[hop],
                    rate_bps=cfg.rate_bps,
                    hop_index=hop,
                    cycle=cycle,
                )
            )

    bundles = []
    weights = [m[0] for m in cfg.mix]
    for i in range(cfg.bundle_count):
        priority = rng.choices(range(3), weights=weights)[0]
        _, (lo, hi), (exp_lo, exp_hi) = cfg.mix[priority]
        created = rng.uniform(0.0, cfg.creation_cycles * cfg.period)
        bundles.append(
            BundleSpec(
                bundle_id=f"{cfg.name}-{i:04d}",
                source=cfg.path[0],
                destination=cfg.path[-1],
                payload_len=rng.randint(lo, hi),
                created_at=created,
                expires_at=created + rng.uniform(exp_lo, exp_hi),
                priority=priority,
            )
        )
    bundles.sort(key=lambda b: (b.created_at, b.bundle_id))

    return Scenario(
        name=cfg.name,
        description=cfg.description,
        path=cfg.path,
        windows=tuple(windows),
        bundles=tuple(bundles),
        horizon=cfg.cycles * cfg.period,
        seed=seed,
        synthetic=True,
    )


# --------------------------------------------------------------------------
# Tide contender (store-carry-forward via the core API)
# --------------------------------------------------------------------------


def run_tide(scenario: Scenario, core=None) -> RunResult:
    """Run store-carry-forward with custody transfer + plan_transfers.

    ``core`` is a namespace with Bundle/Priority/Node/TideWindow/
    ContactPlan/plan_transfers/HEADER_BYTES per CONTRACT.md; defaults to
    the real slice-A core. Raises RuntimeError if no core is available.
    """
    core = core if core is not None else CORE
    if core is None:
        raise RuntimeError(
            "tide contender needs the core slice (tidesync.bundle/node/tide), "
            f"which is not present yet: {CORE_IMPORT_ERROR}"
        )

    total_offered = sum(b.payload_len for b in scenario.bundles) + 1_000_000
    nodes = {
        node_id: core.Node(node_id, capacity_bytes=total_offered)
        for node_id in scenario.path
    }
    source_node = nodes[scenario.source]
    specs = {b.bundle_id: b for b in scenario.bundles}
    available_at = {}  # bundle_id -> when its current holder received it

    # Build the contact plan through the core API and read windows back
    # from it, deduplicated, in cycle/hop processing order.
    spec_by_key = {}
    core_windows = []
    for w in scenario.windows:
        cw = core.TideWindow(
            peer_a=w.peer_a, peer_b=w.peer_b, start=w.start, end=w.end,
            rate_bps=w.rate_bps,
        )
        spec_by_key[(w.peer_a, w.peer_b, w.start)] = w
        core_windows.append(cw)
    plan = core.ContactPlan(core_windows)
    seen_keys = set()
    ordered = []
    for node_id in scenario.path:
        for cw in plan.windows_for(node_id):
            key = (cw.peer_a, cw.peer_b, cw.start)
            if key not in seen_keys:
                seen_keys.add(key)
                ordered.append((spec_by_key[key], cw))
    ordered.sort(key=lambda pair: (pair[0].cycle, pair[0].hop_index, pair[0].start))

    result = RunResult(scenario=scenario.name, contender="tide",
                       sent=len(scenario.bundles))
    pending = list(scenario.bundles)  # sorted by created_at
    next_inject = 0

    def inject(up_to: float) -> None:
        nonlocal next_inject
        while next_inject < len(pending) and pending[next_inject].created_at <= up_to:
            spec = pending[next_inject]
            next_inject += 1
            bundle = core.Bundle(
                bundle_id=spec.bundle_id,
                source=spec.source,
                destination=spec.destination,
                payload=b"\x5a" * spec.payload_len,
                created_at=spec.created_at,
                expires_at=spec.expires_at,
                priority=core.Priority(spec.priority),
                custody_history=[spec.source],
            )
            available_at[spec.bundle_id] = spec.created_at
            source_node.accept(bundle, spec.created_at)

    for wspec, cwindow in ordered:
        inject(wspec.end)
        sender = nodes[wspec.peer_a]
        peer_id = wspec.peer_b
        planned = core.plan_transfers(sender, peer_id, cwindow, wspec.start)
        cursor = wspec.start
        for bundle_id in planned:
            bundle = sender.get(bundle_id)
            if bundle is None:
                continue
            tx = bundle.size / wspec.rate_bps
            start = max(cursor, available_at.get(bundle_id, wspec.start))
            complete = start + tx
            if complete > wspec.end or complete >= bundle.expires_at:
                continue  # would not finish in-window / before expiry
            if not sender.transfer_to(nodes[peer_id], bundle_id, complete):
                continue  # custody refused: no payload bytes transmitted
            result.total_bytes += bundle.size
            result.attempts += 1
            cursor = complete
            available_at[bundle_id] = complete
            if peer_id == scenario.destination:
                nodes[peer_id].mark_delivered(bundle_id)
                spec = specs[bundle_id]
                result.deliveries.append(
                    Delivery(bundle_id, complete, complete - spec.created_at)
                )

    inject(scenario.horizon)
    return _account(result, scenario)


# --------------------------------------------------------------------------
# Naive contender (no storage at relays; pure, needs no core)
# --------------------------------------------------------------------------


def run_naive(scenario: Scenario, header: int = None) -> RunResult:
    """Run the no-store contender on the identical synthetic scenario.

    Attempts start at each first-hop window (or at creation, if created
    mid-window), in priority-by-expiry order, sharing window capacity.
    A hop traversal consumes that window's capacity and counts
    payload+header bytes even if a later hop then fails.
    """
    header = HEADER_BYTES_FALLBACK if header is None else header
    hops = len(scenario.path) - 1
    windows_by_hop = [scenario.hop_windows(h) for h in range(hops)]
    used = {id(w): 0.0 for w in scenario.windows}  # window -> bytes used

    result = RunResult(scenario=scenario.name, contender="naive",
                       sent=len(scenario.bundles))
    delivered_ids = set()

    for first in windows_by_hop[0]:
        pending = [
            b for b in scenario.bundles
            if b.bundle_id not in delivered_ids
            and b.created_at <= first.end
            and b.expires_at > first.start
        ]
        pending.sort(key=lambda b: b.queue_key())
        cursor = first.start  # first-hop channel availability
        for spec in pending:
            size = spec.size(header)
            tx = size / first.rate_bps
            start = max(cursor, spec.created_at)
            complete = start + tx
            if complete > first.end:
                continue  # does not fit this window; retry next cycle
            # Attempt: traverse hop by hop inside overlapping windows.
            result.attempts += 1
            cursor = complete
            used[id(first)] += size
            result.total_bytes += size
            arrival = complete
            ok = complete < spec.expires_at
            for hop in range(1, hops):
                if not ok:
                    break
                window = _open_window(windows_by_hop[hop], arrival)
                if window is None:
                    ok = False
                    break
                hop_complete = arrival + size / window.rate_bps
                if hop_complete > window.end or used[id(window)] + size > window.capacity_bytes:
                    ok = False
                    break
                used[id(window)] += size
                result.total_bytes += size
                arrival = hop_complete
                if arrival >= spec.expires_at:
                    ok = False
            if ok:
                delivered_ids.add(spec.bundle_id)
                result.deliveries.append(
                    Delivery(spec.bundle_id, arrival, arrival - spec.created_at)
                )

    return _account(result, scenario)


def _open_window(windows: list, now: float):
    for w in windows:
        if w.is_open(now):
            return w
        if w.start > now:
            break
    return None


# --------------------------------------------------------------------------
# Whole benchmark
# --------------------------------------------------------------------------


def run_scenario(name: str, seed: int = 42, core=None) -> dict:
    """{'tide': RunResult, 'naive': RunResult} for one scenario."""
    scenario = build_scenario(name, seed)
    return {
        "tide": run_tide(scenario, core=core),
        "naive": run_naive(scenario, header=header_bytes(core)),
    }


def build_results(seed: int = 42, core=None) -> dict:
    """Contracted bench/results.json document (synthetic, seeded)."""
    scenarios = {}
    for name in SCENARIO_NAMES:
        runs = run_scenario(name, seed=seed, core=core)
        scenarios[name] = {who: runs[who].metrics() for who in ("tide", "naive")}
    return {
        "seed": seed,
        "synthetic": True,
        "generated_by": "bench/benchmark.py",
        "scenarios": scenarios,
    }
