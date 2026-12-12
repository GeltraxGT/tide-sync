"""Core tests for slice A: bundle, node custody, tide planning.

Invariants under test (CONTRACT.md): custody is never lost on
refusal; expired bundles are never accepted, planned, or transferred;
duplicates are refused by id even after delivery (seen set); queue
order is priority-then-expiry; plan never exceeds window capacity;
to_dict/from_dict round-trips exactly.
"""

from __future__ import annotations

import json
import unittest

from tidesync import (
    HEADER_BYTES,
    Bundle,
    ContactPlan,
    Node,
    Priority,
    TideWindow,
    plan_transfers,
    queue_key,
)
from tidesync.bundle import HEADER_BYTES as BUNDLE_HEADER_BYTES


def make_bundle(bundle_id="b1", payload=b"hello", created_at=0.0,
                expires_at=1000.0, priority=Priority.NORMAL,
                source="shore-a", destination="shore-b", **kwargs):
    return Bundle(
        bundle_id=bundle_id,
        source=source,
        destination=destination,
        payload=payload,
        created_at=created_at,
        expires_at=expires_at,
        priority=priority,
        **kwargs,
    )


class TestBundle(unittest.TestCase):
    def test_priority_values(self):
        self.assertEqual(int(Priority.BULK), 0)
        self.assertEqual(int(Priority.NORMAL), 1)
        self.assertEqual(int(Priority.URGENT), 2)
        self.assertLess(Priority.BULK, Priority.NORMAL)
        self.assertLess(Priority.NORMAL, Priority.URGENT)

    def test_header_bytes(self):
        self.assertEqual(HEADER_BYTES, 64)
        self.assertEqual(BUNDLE_HEADER_BYTES, 64)

    def test_size_includes_header(self):
        self.assertEqual(make_bundle(payload=b"").size, HEADER_BYTES)
        self.assertEqual(make_bundle(payload=b"x" * 10).size, 10 + HEADER_BYTES)
        self.assertEqual(make_bundle(payload=b"\x00\xff" * 50).size, 100 + HEADER_BYTES)

    def test_is_expired_boundary(self):
        bundle = make_bundle(expires_at=100.0)
        self.assertFalse(bundle.is_expired(0.0))
        self.assertFalse(bundle.is_expired(99.999))
        self.assertTrue(bundle.is_expired(100.0))  # now >= expires_at
        self.assertTrue(bundle.is_expired(101.0))

    def test_remaining_floors_at_zero(self):
        bundle = make_bundle(expires_at=100.0)
        self.assertEqual(bundle.remaining(0.0), 100.0)
        self.assertEqual(bundle.remaining(40.0), 60.0)
        self.assertEqual(bundle.remaining(100.0), 0.0)
        self.assertEqual(bundle.remaining(250.0), 0.0)

    def test_custody_history_defaults_to_source_first(self):
        self.assertEqual(make_bundle(source="a").custody_history, ["a"])
        explicit = make_bundle(source="a", custody_history=["a", "relay"])
        self.assertEqual(explicit.custody_history, ["a", "relay"])

    def test_defaults(self):
        bundle = make_bundle()
        self.assertEqual(bundle.priority, Priority.NORMAL)
        self.assertEqual(bundle.hops, 0)

    def test_fingerprint_stable_and_hex(self):
        a, b = make_bundle(), make_bundle()
        self.assertEqual(a.fingerprint(), b.fingerprint())
        self.assertEqual(len(a.fingerprint()), 64)
        int(a.fingerprint(), 16)  # valid hex

    def test_fingerprint_changes_with_payload_id_and_endpoints(self):
        base = make_bundle().fingerprint()
        self.assertNotEqual(base, make_bundle(payload=b"other").fingerprint())
        self.assertNotEqual(base, make_bundle(bundle_id="b2").fingerprint())
        self.assertNotEqual(base, make_bundle(source="elsewhere").fingerprint())
        self.assertNotEqual(base, make_bundle(destination="elsewhere").fingerprint())

    def test_fingerprint_field_boundaries_unambiguous(self):
        one = make_bundle(bundle_id="ab", source="c").fingerprint()
        two = make_bundle(bundle_id="a", source="bc").fingerprint()
        self.assertNotEqual(one, two)

    def test_fingerprint_ignores_priority_and_hops(self):
        a = make_bundle(priority=Priority.BULK)
        b = make_bundle(priority=Priority.URGENT, hops=3)
        self.assertEqual(a.fingerprint(), b.fingerprint())

    def test_dict_round_trip_exact(self):
        bundle = make_bundle(
            payload=bytes(range(256)),
            created_at=12.5,
            expires_at=999.25,
            priority=Priority.URGENT,
            custody_history=["shore-a", "ferry", "relay-2"],
            hops=2,
        )
        restored = Bundle.from_dict(bundle.to_dict())
        self.assertEqual(restored, bundle)
        self.assertEqual(restored.to_dict(), bundle.to_dict())

    def test_dict_round_trip_empty_payload_and_bulk(self):
        bundle = make_bundle(payload=b"", priority=Priority.BULK)
        self.assertEqual(Bundle.from_dict(bundle.to_dict()), bundle)

    def test_to_dict_is_json_safe(self):
        bundle = make_bundle(payload=b"\x00\xff\xfe binary \x80")
        text = json.dumps(bundle.to_dict())  # must not raise
        restored = Bundle.from_dict(json.loads(text))
        self.assertEqual(restored, bundle)
        self.assertEqual(restored.payload, bundle.payload)

    def test_to_dict_payload_is_base64_string(self):
        d = make_bundle(payload=b"hello").to_dict()
        self.assertIsInstance(d["payload"], str)
        self.assertEqual(d["payload"], "aGVsbG8=")
        self.assertEqual(d["priority"], 1)


class TestNodeAccept(unittest.TestCase):
    def test_accept_stores_and_appends_custody(self):
        node = Node("relay")
        bundle = make_bundle(source="shore-a")
        self.assertTrue(node.accept(bundle, now=0.0))
        self.assertTrue(node.has("b1"))
        self.assertIs(node.get("b1"), bundle)
        self.assertEqual(node.stored_ids(), ["b1"])
        self.assertEqual(bundle.custody_history, ["shore-a", "relay"])
        self.assertEqual(node.used_bytes(), bundle.size)

    def test_accept_at_source_does_not_duplicate_custody_entry(self):
        node = Node("shore-a")
        bundle = make_bundle(source="shore-a")
        self.assertTrue(node.accept(bundle, now=0.0))
        self.assertEqual(bundle.custody_history, ["shore-a"])

    def test_expired_never_accepted(self):
        node = Node("relay")
        bundle = make_bundle(expires_at=10.0)
        self.assertFalse(node.accept(bundle, now=10.0))
        self.assertFalse(node.accept(bundle, now=11.0))
        self.assertFalse(node.has("b1"))
        self.assertEqual(node.used_bytes(), 0)
        self.assertEqual(bundle.custody_history, ["shore-a"])  # unchanged

    def test_duplicate_refused_while_stored(self):
        node = Node("relay")
        self.assertTrue(node.accept(make_bundle(), now=0.0))
        # Same id, different object/payload: still a duplicate by id.
        self.assertFalse(node.accept(make_bundle(payload=b"different"), now=1.0))
        self.assertEqual(node.stored_ids(), ["b1"])
        self.assertEqual(node.get("b1").payload, b"hello")

    def test_duplicate_refused_after_delivery(self):
        node = Node("shore-b")
        bundle = make_bundle(destination="shore-b")
        self.assertTrue(node.accept(bundle, now=0.0))
        self.assertIs(node.mark_delivered("b1"), bundle)
        self.assertFalse(node.has("b1"))
        # Seen set survives delivery: re-offer is refused.
        self.assertFalse(node.accept(make_bundle(destination="shore-b"), now=1.0))
        self.assertFalse(node.has("b1"))

    def test_duplicate_refused_after_transfer_away(self):
        a, b = Node("a"), Node("b")
        bundle = make_bundle(source="a")
        self.assertTrue(a.accept(bundle, now=0.0))
        self.assertTrue(a.transfer_to(b, "b1", now=1.0))
        self.assertFalse(a.accept(make_bundle(source="a"), now=2.0))

    def test_capacity_refusal(self):
        bundle = make_bundle(payload=b"x" * 100)  # size 164
        node = Node("relay", capacity_bytes=bundle.size - 1)
        self.assertFalse(node.accept(bundle, now=0.0))
        self.assertFalse(node.has("b1"))
        self.assertEqual(node.used_bytes(), 0)

    def test_capacity_exact_fit_accepted(self):
        one = make_bundle("b1", payload=b"x" * 36)  # size 100
        two = make_bundle("b2", payload=b"y" * 36)
        node = Node("relay", capacity_bytes=200)
        self.assertTrue(node.accept(one, now=0.0))
        self.assertTrue(node.accept(two, now=0.0))
        self.assertEqual(node.used_bytes(), 200)
        self.assertFalse(node.accept(make_bundle("b3", payload=b""), now=0.0))

    def test_accept_purges_expired_to_free_space(self):
        stale = make_bundle("stale", payload=b"x" * 36, expires_at=10.0)
        fresh = make_bundle("fresh", payload=b"y" * 36, expires_at=1000.0)
        node = Node("relay", capacity_bytes=100)
        self.assertTrue(node.accept(stale, now=0.0))
        # At now=20 the stored bundle is expired; accept must purge it
        # first, freeing exactly enough room for the fresh bundle.
        self.assertTrue(node.accept(fresh, now=20.0))
        self.assertEqual(node.stored_ids(), ["fresh"])
        self.assertEqual(node.used_bytes(), 100)

    def test_get_and_has_unknown(self):
        node = Node("relay")
        self.assertFalse(node.has("nope"))
        self.assertIsNone(node.get("nope"))
        self.assertEqual(node.stored_ids(), [])
        self.assertEqual(node.used_bytes(), 0)


class TestNodePurgeQueueDeliver(unittest.TestCase):
    def test_purge_expired_returns_removed_ids(self):
        node = Node("relay")
        node.accept(make_bundle("a", expires_at=10.0), now=0.0)
        node.accept(make_bundle("b", expires_at=100.0), now=0.0)
        node.accept(make_bundle("c", expires_at=10.0), now=0.0)
        self.assertEqual(node.purge_expired(now=10.0), ["a", "c"])
        self.assertEqual(node.stored_ids(), ["b"])
        self.assertEqual(node.purge_expired(now=10.0), [])

    def test_queue_excludes_expired(self):
        node = Node("relay")
        node.accept(make_bundle("live", expires_at=100.0), now=0.0)
        node.accept(make_bundle("dead", expires_at=10.0), now=0.0)
        self.assertEqual([b.bundle_id for b in node.queue(now=50.0)], ["live"])

    def test_queue_order_priority_then_expiry(self):
        node = Node("relay")
        node.accept(make_bundle("bulk-soon", priority=Priority.BULK,
                                expires_at=10.0), now=0.0)
        node.accept(make_bundle("normal-soon", priority=Priority.NORMAL,
                                expires_at=10.0), now=0.0)
        node.accept(make_bundle("urgent-late", priority=Priority.URGENT,
                                expires_at=900.0), now=0.0)
        node.accept(make_bundle("urgent-soon", priority=Priority.URGENT,
                                expires_at=100.0), now=0.0)
        node.accept(make_bundle("normal-late", priority=Priority.NORMAL,
                                expires_at=900.0), now=0.0)
        order = [b.bundle_id for b in node.queue(now=0.0)]
        self.assertEqual(
            order,
            ["urgent-soon", "urgent-late", "normal-soon", "normal-late", "bulk-soon"],
        )

    def test_queue_key_tuple_shape_and_tiebreaks(self):
        bundle = make_bundle("b1", created_at=5.0, expires_at=50.0,
                             priority=Priority.URGENT)
        self.assertEqual(queue_key(bundle), (-2, 50.0, 5.0, "b1"))
        # Same priority + expiry: earlier created first, then bundle_id.
        node = Node("relay")
        node.accept(make_bundle("z", created_at=1.0, expires_at=50.0), now=0.0)
        node.accept(make_bundle("a", created_at=1.0, expires_at=50.0), now=0.0)
        node.accept(make_bundle("m", created_at=0.0, expires_at=50.0), now=0.0)
        self.assertEqual([b.bundle_id for b in node.queue(0.0)], ["m", "a", "z"])

    def test_mark_delivered_unknown_and_frees_space(self):
        node = Node("shore-b", capacity_bytes=100)
        self.assertIsNone(node.mark_delivered("nope"))
        node.accept(make_bundle("b1", payload=b"x" * 36), now=0.0)
        self.assertEqual(node.used_bytes(), 100)
        delivered = node.mark_delivered("b1")
        self.assertEqual(delivered.bundle_id, "b1")
        self.assertEqual(node.used_bytes(), 0)
        self.assertIsNone(node.mark_delivered("b1"))  # already gone


class TestCustodyTransfer(unittest.TestCase):
    def test_successful_transfer_moves_custody_and_counts_hop(self):
        a, b = Node("a"), Node("b")
        bundle = make_bundle(source="a")
        a.accept(bundle, now=0.0)
        self.assertTrue(a.transfer_to(b, "b1", now=1.0))
        self.assertFalse(a.has("b1"))
        self.assertTrue(b.has("b1"))
        self.assertEqual(bundle.hops, 1)
        self.assertEqual(bundle.custody_history, ["a", "b"])
        self.assertEqual(a.used_bytes(), 0)
        self.assertEqual(b.used_bytes(), bundle.size)

    def test_custody_never_lost_on_capacity_refusal(self):
        a = Node("a")
        full = Node("b", capacity_bytes=10)  # smaller than any bundle
        bundle = make_bundle(source="a")
        a.accept(bundle, now=0.0)
        self.assertFalse(a.transfer_to(full, "b1", now=1.0))
        self.assertTrue(a.has("b1"))  # custody kept
        self.assertFalse(full.has("b1"))
        self.assertEqual(bundle.hops, 0)
        self.assertEqual(bundle.custody_history, ["a"])

    def test_custody_never_lost_on_duplicate_refusal(self):
        a, b = Node("a"), Node("b")
        bundle = make_bundle(source="a")
        a.accept(bundle, now=0.0)
        # b has already seen this id (delivered earlier): must refuse.
        b.accept(make_bundle(source="a"), now=0.0)
        b.mark_delivered("b1")
        self.assertFalse(a.transfer_to(b, "b1", now=1.0))
        self.assertTrue(a.has("b1"))
        self.assertEqual(bundle.hops, 0)

    def test_expired_never_transferred_and_is_purged(self):
        a, b = Node("a"), Node("b")
        bundle = make_bundle(source="a", expires_at=10.0)
        a.accept(bundle, now=0.0)
        self.assertFalse(a.transfer_to(b, "b1", now=10.0))
        self.assertFalse(a.has("b1"))  # purged, not kept
        self.assertFalse(b.has("b1"))
        self.assertEqual(bundle.hops, 0)
        self.assertEqual(bundle.custody_history, ["a"])

    def test_transfer_unknown_id(self):
        a, b = Node("a"), Node("b")
        self.assertFalse(a.transfer_to(b, "nope", now=0.0))

    def test_multi_hop_custody_chain(self):
        nodes = [Node(name) for name in ("a", "ferry", "relay", "b")]
        bundle = make_bundle(source="a", destination="b")
        nodes[0].accept(bundle, now=0.0)
        for src, dst in zip(nodes, nodes[1:]):
            self.assertTrue(src.transfer_to(dst, "b1", now=1.0))
        self.assertEqual(bundle.hops, 3)
        self.assertEqual(bundle.custody_history, ["a", "ferry", "relay", "b"])
        self.assertIs(nodes[-1].mark_delivered("b1"), bundle)


class TestTideWindow(unittest.TestCase):
    def test_duration_and_capacity(self):
        window = TideWindow("a", "b", start=100.0, end=700.0, rate_bps=1000.0)
        self.assertEqual(window.duration, 600.0)
        self.assertEqual(window.capacity_bytes, 600_000.0)

    def test_involves_and_other(self):
        window = TideWindow("a", "b", 0.0, 10.0, 1.0)
        self.assertTrue(window.involves("a"))
        self.assertTrue(window.involves("b"))
        self.assertFalse(window.involves("c"))
        self.assertEqual(window.other("a"), "b")
        self.assertEqual(window.other("b"), "a")
        with self.assertRaises(ValueError):
            window.other("c")

    def test_is_open_boundaries(self):
        window = TideWindow("a", "b", start=100.0, end=200.0, rate_bps=1.0)
        self.assertFalse(window.is_open(99.999))
        self.assertTrue(window.is_open(100.0))
        self.assertTrue(window.is_open(199.999))
        self.assertFalse(window.is_open(200.0))

    def test_window_is_frozen(self):
        window = TideWindow("a", "b", 0.0, 10.0, 1.0)
        with self.assertRaises(Exception):
            window.start = 5.0  # type: ignore[misc]


class TestContactPlan(unittest.TestCase):
    def setUp(self):
        self.w1 = TideWindow("a", "b", 300.0, 400.0, 10.0)
        self.w2 = TideWindow("a", "b", 100.0, 200.0, 10.0)
        self.w3 = TideWindow("b", "c", 150.0, 250.0, 10.0)
        self.w4 = TideWindow("c", "d", 50.0, 60.0, 10.0)
        # Deliberately unsorted input.
        self.plan = ContactPlan([self.w1, self.w3, self.w4, self.w2])

    def test_windows_for_sorted_by_start(self):
        self.assertEqual(self.plan.windows_for("a"), [self.w2, self.w1])
        self.assertEqual(self.plan.windows_for("b"), [self.w2, self.w3, self.w1])
        self.assertEqual(self.plan.windows_for("nobody"), [])

    def test_next_window(self):
        self.assertIs(self.plan.next_window("a", after=0.0), self.w2)
        self.assertIs(self.plan.next_window("a", after=99.0), self.w2)
        # Strictly after: at/inside w2, the next window is w1.
        self.assertIs(self.plan.next_window("a", after=100.0), self.w1)
        self.assertIs(self.plan.next_window("a", after=150.0), self.w1)
        self.assertIsNone(self.plan.next_window("a", after=300.0))
        self.assertIsNone(self.plan.next_window("nobody", after=0.0))

    def test_windows_between_either_order(self):
        self.assertEqual(self.plan.windows_between("a", "b"), [self.w2, self.w1])
        self.assertEqual(self.plan.windows_between("b", "a"), [self.w2, self.w1])
        self.assertEqual(self.plan.windows_between("b", "c"), [self.w3])
        self.assertEqual(self.plan.windows_between("a", "d"), [])

    def test_empty_plan(self):
        plan = ContactPlan([])
        self.assertEqual(plan.windows_for("a"), [])
        self.assertIsNone(plan.next_window("a", after=0.0))
        self.assertEqual(plan.windows_between("a", "b"), [])


class TestPlanTransfers(unittest.TestCase):
    def window(self, capacity):
        # duration 1s x rate = capacity bytes
        return TideWindow("relay", "peer", start=0.0, end=1.0,
                          rate_bps=float(capacity))

    def test_destination_first_then_relay(self):
        node = Node("relay")
        # Relay bundle is more urgent, but destination bundles go first.
        node.accept(make_bundle("relay-urgent", destination="far",
                                priority=Priority.URGENT), now=0.0)
        node.accept(make_bundle("dest-bulk", destination="peer",
                                priority=Priority.BULK), now=0.0)
        node.accept(make_bundle("dest-urgent", destination="peer",
                                priority=Priority.URGENT), now=0.0)
        planned = plan_transfers(node, "peer", self.window(10_000), now=0.0)
        self.assertEqual(planned, ["dest-urgent", "dest-bulk", "relay-urgent"])

    def test_plan_never_exceeds_window_capacity(self):
        node = Node("relay")
        for i in range(5):
            node.accept(make_bundle(f"b{i}", payload=b"x" * 36,
                                    destination="peer"), now=0.0)  # size 100 each
        planned = plan_transfers(node, "peer", self.window(250), now=0.0)
        self.assertEqual(len(planned), 2)
        total = sum(node.get(bid).size for bid in planned)
        self.assertLessEqual(total, 250)

    def test_plan_exact_capacity_fit(self):
        node = Node("relay")
        node.accept(make_bundle("b1", payload=b"x" * 36, destination="peer"), now=0.0)
        node.accept(make_bundle("b2", payload=b"x" * 36, destination="peer"), now=0.0)
        planned = plan_transfers(node, "peer", self.window(200), now=0.0)
        self.assertEqual(planned, ["b1", "b2"])

    def test_plan_skips_oversized_and_fits_smaller_later(self):
        node = Node("relay")
        node.accept(make_bundle("big", payload=b"x" * 936, destination="peer",
                                priority=Priority.URGENT), now=0.0)  # size 1000
        node.accept(make_bundle("small", payload=b"", destination="peer",
                                priority=Priority.BULK), now=0.0)  # size 64
        planned = plan_transfers(node, "peer", self.window(100), now=0.0)
        self.assertEqual(planned, ["small"])

    def test_expired_never_planned(self):
        node = Node("relay")
        node.accept(make_bundle("dead", destination="peer", expires_at=10.0,
                                priority=Priority.URGENT), now=0.0)
        node.accept(make_bundle("live", destination="peer", expires_at=100.0), now=0.0)
        planned = plan_transfers(node, "peer", self.window(10_000), now=50.0)
        self.assertEqual(planned, ["live"])

    def test_plan_empty_node_and_zero_capacity(self):
        node = Node("relay")
        self.assertEqual(plan_transfers(node, "peer", self.window(1000), now=0.0), [])
        node.accept(make_bundle("b1", destination="peer"), now=0.0)
        self.assertEqual(plan_transfers(node, "peer", self.window(0), now=0.0), [])

    def test_plan_does_not_mutate_node(self):
        node = Node("relay")
        node.accept(make_bundle("b1", destination="peer"), now=0.0)
        plan_transfers(node, "peer", self.window(10_000), now=0.0)
        self.assertEqual(node.stored_ids(), ["b1"])
        self.assertEqual(node.get("b1").hops, 0)

    def test_planned_bundles_transfer_in_order(self):
        relay, peer = Node("relay"), Node("peer", capacity_bytes=200)
        relay.accept(make_bundle("b1", payload=b"x" * 36, destination="peer"), now=0.0)
        relay.accept(make_bundle("b2", payload=b"x" * 36, destination="peer"), now=0.0)
        relay.accept(make_bundle("b3", payload=b"x" * 36, destination="peer"), now=0.0)
        planned = plan_transfers(relay, "peer", self.window(200), now=0.0)
        for bundle_id in planned:
            self.assertTrue(relay.transfer_to(peer, bundle_id, now=0.0))
        self.assertEqual(sorted(peer.stored_ids()), ["b1", "b2"])
        self.assertEqual(relay.stored_ids(), ["b3"])


if __name__ == "__main__":
    unittest.main()
