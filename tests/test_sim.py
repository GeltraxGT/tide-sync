"""Tests for tidesync.sim (slice B).

The pure scenario/naive/metrics code is tested directly. The tide
contender is tested against small fake core doubles implementing the
CONTRACT.md API surface sim uses, so this suite is green before slice A
merges; integration tests against the real core are skipUnless it is
present and run automatically once it lands.
"""

import unittest
from dataclasses import dataclass, field
from enum import IntEnum
from types import SimpleNamespace

from tidesync import sim


# ---------------------------------------------------------------------------
# Fake core doubles (contract surface only; NOT the real slice-A core)
# ---------------------------------------------------------------------------


class FakePriority(IntEnum):
    BULK = 0
    NORMAL = 1
    URGENT = 2


@dataclass
class FakeBundle:
    bundle_id: str
    source: str
    destination: str
    payload: bytes
    created_at: float
    expires_at: float
    priority: FakePriority = FakePriority.NORMAL
    custody_history: list = field(default_factory=list)
    hops: int = 0

    @property
    def size(self):
        return len(self.payload) + 64

    def is_expired(self, now):
        return now >= self.expires_at


def fake_queue_key(bundle):
    return (-int(bundle.priority), bundle.expires_at,
            bundle.created_at, bundle.bundle_id)


class FakeNode:
    def __init__(self, node_id, capacity_bytes=10_000_000):
        self.node_id = node_id
        self.capacity_bytes = capacity_bytes
        self._store = {}
        self._seen = set()

    def accept(self, bundle, now):
        if bundle.is_expired(now) or bundle.bundle_id in self._seen:
            return False
        self.purge_expired(now)
        if self.used_bytes() + bundle.size > self.capacity_bytes:
            return False
        self._store[bundle.bundle_id] = bundle
        self._seen.add(bundle.bundle_id)
        if not bundle.custody_history or bundle.custody_history[-1] != self.node_id:
            bundle.custody_history.append(self.node_id)
        return True

    def has(self, bundle_id):
        return bundle_id in self._store

    def get(self, bundle_id):
        return self._store.get(bundle_id)

    def stored_ids(self):
        return list(self._store)

    def used_bytes(self):
        return sum(b.size for b in self._store.values())

    def purge_expired(self, now):
        gone = [i for i, b in self._store.items() if b.is_expired(now)]
        for i in gone:
            del self._store[i]
        return gone

    def queue(self, now):
        return sorted(
            (b for b in self._store.values() if not b.is_expired(now)),
            key=fake_queue_key,
        )

    def transfer_to(self, other, bundle_id, now):
        bundle = self._store.get(bundle_id)
        if bundle is None:
            return False
        if bundle.is_expired(now):
            self.purge_expired(now)
            return False
        if not other.accept(bundle, now):
            return False
        del self._store[bundle_id]
        bundle.hops += 1
        return True

    def mark_delivered(self, bundle_id):
        return self._store.pop(bundle_id, None)


@dataclass(frozen=True)
class FakeTideWindow:
    peer_a: str
    peer_b: str
    start: float
    end: float
    rate_bps: float

    @property
    def duration(self):
        return self.end - self.start

    @property
    def capacity_bytes(self):
        return self.duration * self.rate_bps

    def involves(self, node_id):
        return node_id in (self.peer_a, self.peer_b)

    def other(self, node_id):
        return self.peer_b if node_id == self.peer_a else self.peer_a

    def is_open(self, now):
        return self.start <= now < self.end


class FakeContactPlan:
    def __init__(self, windows):
        self._windows = list(windows)

    def windows_for(self, node_id):
        return sorted(
            (w for w in self._windows if w.involves(node_id)),
            key=lambda w: w.start,
        )

    def next_window(self, node_id, after):
        for w in self.windows_for(node_id):
            if w.start > after:
                return w
        return None

    def windows_between(self, a, b):
        return [w for w in self._windows
                if {w.peer_a, w.peer_b} == {a, b}]


def fake_plan_transfers(node, peer_id, window, now):
    queued = node.queue(now)
    ordered = ([b for b in queued if b.destination == peer_id]
               + [b for b in queued if b.destination != peer_id])
    planned, total = [], 0
    for bundle in ordered:
        if total + bundle.size <= window.capacity_bytes:
            planned.append(bundle.bundle_id)
            total += bundle.size
    return planned


FAKE_CORE = SimpleNamespace(
    Bundle=FakeBundle,
    Priority=FakePriority,
    Node=FakeNode,
    TideWindow=FakeTideWindow,
    ContactPlan=FakeContactPlan,
    plan_transfers=fake_plan_transfers,
    HEADER_BYTES=64,
)


# ---------------------------------------------------------------------------
# Scenario generation (pure)
# ---------------------------------------------------------------------------


class ScenarioTests(unittest.TestCase):
    def test_synthetic_and_deterministic(self):
        for name in sim.SCENARIO_NAMES:
            a = sim.build_scenario(name, seed=42)
            b = sim.build_scenario(name, seed=42)
            self.assertTrue(a.synthetic)
            self.assertEqual(a.bundles, b.bundles)
            self.assertEqual(a.windows, b.windows)
            other = sim.build_scenario(name, seed=7)
            self.assertNotEqual(a.bundles, other.bundles)

    def test_unknown_scenario(self):
        with self.assertRaises(ValueError):
            sim.build_scenario("carrier-pigeon")

    def test_satellite_pattern(self):
        s = sim.build_scenario("satellite")
        self.assertEqual(s.path, ("shore-a", "relay-1", "relay-2", "shore-b"))
        for hop in range(3):
            wins = s.hop_windows(hop)
            self.assertTrue(all(w.duration == 600 for w in wins))
            starts = [w.start for w in wins]
            self.assertEqual(
                [y - x for x, y in zip(starts, starts[1:])],
                [5400] * (len(starts) - 1),
            )
        # Phase-offset per hop.
        phases = [s.hop_windows(h)[0].start for h in range(3)]
        self.assertEqual(len(set(phases)), 3)

    def test_rural_pattern(self):
        s = sim.build_scenario("rural")
        for hop in range(2):
            wins = s.hop_windows(hop)
            self.assertTrue(all(w.duration == 3600 for w in wins))
            starts = [w.start for w in wins]
            self.assertEqual(
                [y - x for x, y in zip(starts, starts[1:])],
                [86400] * (len(starts) - 1),
            )

    def test_ship_ferry_alternates_and_never_overlaps(self):
        s = sim.build_scenario("ship")
        self.assertEqual(s.path, ("port-a", "ferry", "port-b"))
        a_wins, b_wins = s.hop_windows(0), s.hop_windows(1)
        for a in a_wins:
            for b in b_wins:
                self.assertTrue(a.end <= b.start or b.end <= a.start)

    def test_workload_mix(self):
        for name in sim.SCENARIO_NAMES:
            s = sim.build_scenario(name)
            priorities = {b.priority for b in s.bundles}
            self.assertEqual(priorities, {0, 1, 2})
            for b in s.bundles:
                self.assertGreater(b.expires_at, b.created_at)
                self.assertEqual(b.source, s.source)
                self.assertEqual(b.destination, s.destination)


# ---------------------------------------------------------------------------
# Naive contender (pure)
# ---------------------------------------------------------------------------


class NaiveTests(unittest.TestCase):
    def test_determinism_and_accounting(self):
        for name in sim.SCENARIO_NAMES:
            s = sim.build_scenario(name, seed=42)
            r1, r2 = sim.run_naive(s), sim.run_naive(s)
            self.assertEqual(r1.metrics(), r2.metrics())
            self.assertEqual(
                r1.delivered + r1.expired_undelivered + r1.inflight_at_horizon,
                r1.sent,
            )

    def test_expiry_respected(self):
        for name in sim.SCENARIO_NAMES:
            s = sim.build_scenario(name, seed=42)
            specs = {b.bundle_id: b for b in s.bundles}
            for d in sim.run_naive(s).deliveries:
                self.assertLess(d.delivered_at, specs[d.bundle_id].expires_at)
                self.assertGreaterEqual(d.latency_s, 0)

    def test_ship_naive_delivers_nothing_but_wastes_bytes(self):
        # A ferry cannot be at both ports at once: no overlapping-window
        # attempt can succeed, and every retry burns port-A bytes.
        r = sim.run_naive(sim.build_scenario("ship", seed=42))
        self.assertEqual(r.delivered, 0)
        self.assertGreater(r.total_bytes, 0)
        self.assertGreater(r.attempts, 0)
        self.assertIsNone(r.metrics()["bytes_per_delivered"])
        self.assertIsNone(r.metrics()["mean_latency_s"])

    def test_satellite_naive_delivers_something(self):
        # Windows genuinely overlap, so naive is not rigged to zero here.
        r = sim.run_naive(sim.build_scenario("satellite", seed=42))
        self.assertGreater(r.delivered, 0)


# ---------------------------------------------------------------------------
# Tide contender against fake doubles, and against the real core if present
# ---------------------------------------------------------------------------


class TideFakeCoreTests(unittest.TestCase):
    def test_determinism_accounting_expiry(self):
        for name in sim.SCENARIO_NAMES:
            s = sim.build_scenario(name, seed=42)
            r1 = sim.run_tide(s, core=FAKE_CORE)
            r2 = sim.run_tide(sim.build_scenario(name, seed=42), core=FAKE_CORE)
            self.assertEqual(r1.metrics(), r2.metrics(), name)
            self.assertEqual(
                r1.delivered + r1.expired_undelivered + r1.inflight_at_horizon,
                r1.sent, name,
            )
            specs = {b.bundle_id: b for b in s.bundles}
            for d in r1.deliveries:
                self.assertLess(d.delivered_at, specs[d.bundle_id].expires_at)

    def test_tide_beats_naive_on_delivery(self):
        # The honest headline: store-carry-forward delivers at least as
        # much as no-store on identical synthetic patterns, everywhere.
        for name in sim.SCENARIO_NAMES:
            s = sim.build_scenario(name, seed=42)
            tide = sim.run_tide(s, core=FAKE_CORE)
            naive = sim.run_naive(s)
            self.assertGreaterEqual(tide.delivered, naive.delivered, name)

    def test_naive_bytes_per_delivered_worse_where_it_delivers(self):
        # Retry waste: on the retry-heavy satellite pattern naive burns
        # more bytes per delivered bundle than tide.
        s = sim.build_scenario("satellite", seed=42)
        tide = sim.run_tide(s, core=FAKE_CORE).metrics()
        naive = sim.run_naive(s).metrics()
        self.assertGreater(naive["bytes_per_delivered"],
                           tide["bytes_per_delivered"])

    def test_results_schema(self):
        results = sim.build_results(seed=42, core=FAKE_CORE)
        self.assertEqual(results["seed"], 42)
        self.assertIs(results["synthetic"], True)
        self.assertEqual(results["generated_by"], "bench/benchmark.py")
        self.assertEqual(set(results["scenarios"]), set(sim.SCENARIO_NAMES))
        expected = {
            "sent", "delivered", "delivery_rate", "mean_latency_s",
            "p95_latency_s", "total_bytes", "bytes_per_delivered",
            "expired_undelivered",
        }
        for contenders in results["scenarios"].values():
            self.assertEqual(set(contenders), {"tide", "naive"})
            for metrics in contenders.values():
                self.assertEqual(set(metrics), expected)


@unittest.skipUnless(sim.HAS_CORE, "core slice A not merged yet")
class TideRealCoreIntegrationTests(unittest.TestCase):
    def test_real_core_all_scenarios(self):
        results = sim.build_results(seed=42)
        self.assertTrue(results["synthetic"])
        for name in sim.SCENARIO_NAMES:
            for run in sim.run_scenario(name, seed=42).values():
                self.assertEqual(
                    run.delivered + run.expired_undelivered
                    + run.inflight_at_horizon,
                    run.sent, name,
                )
                m = run.metrics()
                self.assertGreaterEqual(m["delivery_rate"], 0.0)
                self.assertLessEqual(m["delivery_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
