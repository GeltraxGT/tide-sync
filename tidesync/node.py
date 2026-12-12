"""Node: a store-carry-forward custodian of bundles.

Custody only moves on explicit acceptance by the next node, so a
bundle is never silently dropped between nodes: on refusal the
current custodian keeps it.
"""

from __future__ import annotations

from .bundle import Bundle
from .tide import queue_key


class Node:
    def __init__(self, node_id: str, capacity_bytes: int = 10_000_000) -> None:
        self.node_id = node_id
        self.capacity_bytes = int(capacity_bytes)
        self._store: dict[str, Bundle] = {}
        # Every id ever accepted here, kept after delivery/transfer so
        # duplicates are refused by id even after the bundle leaves.
        self._seen: set[str] = set()

    def accept(self, bundle: Bundle, now: float) -> bool:
        """Take custody of ``bundle``; return True on success.

        Refused (False, no state change to custody) if the bundle is
        expired, is a duplicate (already stored or in the seen set),
        or does not fit after purging expired bundles.
        """
        if bundle.is_expired(now):
            return False
        if bundle.bundle_id in self._store or bundle.bundle_id in self._seen:
            return False
        self.purge_expired(now)
        if self.used_bytes() + bundle.size > self.capacity_bytes:
            return False
        self._store[bundle.bundle_id] = bundle
        self._seen.add(bundle.bundle_id)
        if not bundle.custody_history or bundle.custody_history[-1] != self.node_id:
            bundle.custody_history.append(self.node_id)
        return True

    def has(self, bundle_id: str) -> bool:
        return bundle_id in self._store

    def get(self, bundle_id: str) -> Bundle | None:
        return self._store.get(bundle_id)

    def stored_ids(self) -> list[str]:
        """Ids currently stored, in acceptance order."""
        return list(self._store.keys())

    def used_bytes(self) -> int:
        return sum(bundle.size for bundle in self._store.values())

    def purge_expired(self, now: float) -> list[str]:
        """Remove expired bundles; return the ids removed.

        Seen-set entries are kept, so a purged id is still a duplicate
        if offered again (and an expired bundle is refused anyway).
        """
        removed = [
            bundle_id
            for bundle_id, bundle in self._store.items()
            if bundle.is_expired(now)
        ]
        for bundle_id in removed:
            del self._store[bundle_id]
        return removed

    def queue(self, now: float) -> list[Bundle]:
        """Stored, unexpired bundles ordered by :func:`queue_key`."""
        return sorted(
            (b for b in self._store.values() if not b.is_expired(now)),
            key=queue_key,
        )

    def transfer_to(self, other: "Node", bundle_id: str, now: float) -> bool:
        """Hand custody of ``bundle_id`` to ``other``.

        ``other.accept(...)`` runs first; only on success is the bundle
        removed here and its hop count incremented. On refusal this
        node keeps custody (hops and custody history unchanged).
        Expired bundles never transfer: they are purged here and False
        is returned. Unknown ids return False.
        """
        bundle = self._store.get(bundle_id)
        if bundle is None:
            return False
        if bundle.is_expired(now):
            del self._store[bundle_id]
            return False
        if not other.accept(bundle, now):
            return False
        del self._store[bundle_id]
        bundle.hops += 1
        return True

    def mark_delivered(self, bundle_id: str) -> Bundle | None:
        """Remove a delivered bundle from the store and return it.

        The id stays in the seen set, so a later duplicate offer of
        the same bundle is still refused. Unknown ids return None.
        """
        return self._store.pop(bundle_id, None)
