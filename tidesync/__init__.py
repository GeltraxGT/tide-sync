"""Tide Sync: delay-tolerant sync for intermittent links.

Store-carry-forward bundles, predicted tide windows (contact plans),
priority by expiry, custody transfer. Simulation / reference
implementation with synthetic contact patterns; not a production
DTN stack and not Bundle Protocol (RFC 9171) compliant.
"""

from .bundle import HEADER_BYTES, Bundle, Priority
from .node import Node
from .tide import ContactPlan, TideWindow, plan_transfers, queue_key

__all__ = [
    "HEADER_BYTES",
    "Bundle",
    "Priority",
    "Node",
    "TideWindow",
    "ContactPlan",
    "queue_key",
    "plan_transfers",
]
