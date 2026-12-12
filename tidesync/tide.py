"""Tide windows, contact plans, queue ordering, and transfer planning.

A tide window is a predicted contact between two peers. Planning is
destination-first, then relay, each group in priority-by-expiry queue
order, and never plans more bytes than the window can carry.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .bundle import Bundle

if TYPE_CHECKING:  # avoid a runtime import cycle (node imports queue_key)
    from .node import Node


@dataclass(frozen=True)
class TideWindow:
    peer_a: str
    peer_b: str
    start: float
    end: float
    rate_bps: float  # bytes per second during the window

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    @property
    def capacity_bytes(self) -> float:
        return self.duration * self.rate_bps

    def involves(self, node_id: str) -> bool:
        return node_id == self.peer_a or node_id == self.peer_b

    def other(self, node_id: str) -> str:
        """The peer at the other end of this window from ``node_id``."""
        if node_id == self.peer_a:
            return self.peer_b
        if node_id == self.peer_b:
            return self.peer_a
        raise ValueError(
            f"node {node_id!r} is not a peer of window "
            f"({self.peer_a!r}, {self.peer_b!r})"
        )

    def is_open(self, now: float) -> bool:
        return self.start <= now < self.end


class ContactPlan:
    """A set of predicted tide windows, queryable per node or pair."""

    def __init__(self, windows: list[TideWindow]) -> None:
        self.windows: list[TideWindow] = list(windows)

    def windows_for(self, node_id: str) -> list[TideWindow]:
        """Windows involving ``node_id``, sorted by start."""
        return sorted(
            (w for w in self.windows if w.involves(node_id)),
            key=lambda w: (w.start, w.end, w.peer_a, w.peer_b),
        )

    def next_window(self, node_id: str, after: float) -> TideWindow | None:
        """Earliest window involving ``node_id`` starting after ``after``.

        Strictly after: a window that is already open at ``after``
        (``start <= after``) is the current window, not the next one.
        Returns ``None`` when no future window involves the node.
        """
        for window in self.windows_for(node_id):
            if window.start > after:
                return window
        return None

    def windows_between(self, a: str, b: str) -> list[TideWindow]:
        """Windows between ``a`` and ``b`` (either order), sorted by start."""
        return sorted(
            (w for w in self.windows if w.involves(a) and w.involves(b)),
            key=lambda w: (w.start, w.end, w.peer_a, w.peer_b),
        )


def queue_key(bundle: Bundle) -> tuple:
    """Sort key: urgent first, then earliest expiry (priority by expiry)."""
    return (-int(bundle.priority), bundle.expires_at, bundle.created_at, bundle.bundle_id)


def plan_transfers(
    node: "Node", peer_id: str, window: TideWindow, now: float
) -> list[str]:
    """Bundle ids to send to ``peer_id`` during ``window``, in send order.

    Bundles destined for ``peer_id`` are planned before relay bundles
    (destination-first); each group is in queue order. Greedy fit: a
    bundle is planned only if the running total plus its size fits
    ``window.capacity_bytes``; a bundle that does not fit is skipped
    (a smaller later bundle may still fit), never partially planned.
    Expired bundles are never planned. ``now`` is used only for the
    expiry check, so an upcoming window can be planned in advance.
    """
    queued = node.queue(now)  # unexpired, queue-ordered
    ordered = [b for b in queued if b.destination == peer_id] + [
        b for b in queued if b.destination != peer_id
    ]
    planned: list[str] = []
    total = 0
    for bundle in ordered:
        if total + bundle.size <= window.capacity_bytes:
            planned.append(bundle.bundle_id)
            total += bundle.size
    return planned
