"""Bundle: the unit carried store-carry-forward between nodes.

Times are float seconds on a simulation clock. Sizes are bytes.
Simulation / reference implementation; contact patterns elsewhere in
this project are synthetic. Not a production DTN stack.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass, field
from enum import IntEnum

HEADER_BYTES = 64  # modelled per-bundle wire overhead


class Priority(IntEnum):
    BULK = 0
    NORMAL = 1
    URGENT = 2


@dataclass
class Bundle:
    bundle_id: str
    source: str
    destination: str
    payload: bytes
    created_at: float
    expires_at: float
    priority: Priority = Priority.NORMAL
    custody_history: list[str] = field(default_factory=list)
    hops: int = 0

    def __post_init__(self) -> None:
        # Normalise types so equality / round-trips are exact regardless
        # of whether callers passed ints, bytearray, or a raw int priority.
        self.payload = bytes(self.payload)
        self.created_at = float(self.created_at)
        self.expires_at = float(self.expires_at)
        self.priority = Priority(self.priority)
        self.hops = int(self.hops)
        self.custody_history = list(self.custody_history)
        if not self.custody_history:
            # Custody history is source-first by contract.
            self.custody_history = [self.source]

    @property
    def size(self) -> int:
        """Wire size: payload plus modelled header overhead."""
        return len(self.payload) + HEADER_BYTES

    def is_expired(self, now: float) -> bool:
        return now >= self.expires_at

    def remaining(self, now: float) -> float:
        """Seconds of life left at ``now``, floored at zero."""
        return max(0.0, self.expires_at - now)

    def fingerprint(self) -> str:
        """SHA-256 hex over id + source + destination + payload.

        NUL separators keep field boundaries unambiguous, so e.g.
        ("ab", "c") and ("a", "bc") cannot collide by concatenation.
        """
        digest = hashlib.sha256()
        digest.update(self.bundle_id.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(self.source.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(self.destination.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(self.payload)
        return digest.hexdigest()

    def to_dict(self) -> dict:
        """JSON-safe dict; payload is base64-encoded."""
        return {
            "bundle_id": self.bundle_id,
            "source": self.source,
            "destination": self.destination,
            "payload": base64.b64encode(self.payload).decode("ascii"),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "priority": int(self.priority),
            "custody_history": list(self.custody_history),
            "hops": self.hops,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Bundle":
        """Inverse of :meth:`to_dict`; round-trips exactly."""
        priority = d.get("priority", Priority.NORMAL)
        if isinstance(priority, str):
            priority = Priority[priority]
        return cls(
            bundle_id=d["bundle_id"],
            source=d["source"],
            destination=d["destination"],
            payload=base64.b64decode(d["payload"].encode("ascii")),
            created_at=d["created_at"],
            expires_at=d["expires_at"],
            priority=Priority(priority),
            custody_history=list(d.get("custody_history", [])),
            hops=d.get("hops", 0),
        )
