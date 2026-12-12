# Tide Sync — binding contract

Connections slate 2. GeltraxGT only. Python 3.10+ stdlib only, no dependencies.
Simulation, not a production DTN stack. Contact patterns are synthetic and must
be labelled synthetic wherever numbers are shown.

## Idea

Delay-tolerant sync for intermittent links (satellite passes, rural links,
ships): store-carry-forward bundles, predicted tide windows (contact plans),
priority by expiry, custody transfer. A bundle is carried by whoever holds
custody until the next tide window opens; custody only moves on explicit
acceptance, so a bundle is never silently dropped between nodes.

## Package layout (fixed)

- `tidesync/__init__.py` — re-exports the public names below.
- `tidesync/bundle.py` — `Bundle`, `Priority`.
- `tidesync/node.py` — `Node`.
- `tidesync/tide.py` — `TideWindow`, `ContactPlan`, `queue_key`, `plan_transfers`.
- `tidesync/cli.py` — CLI entry `main(argv=None) -> int` (slice B).
- `bench/benchmark.py` — simulation benchmark, writes `bench/results.json` (slice B).
- `bin/tide` — executable shim calling `tidesync.cli:main` (slice B).
- `web/index.html`, `web/tide.css`, `web/tide.js` — demo (slice C).
- `index.html` — root redirect to `web/` (scaffold).
- `SPEC.md` — RFC-style specification (slice C).
- `tests/` — unittest suites per slice; CI runs
  `python -m unittest discover -s tests -v` on 3.10 and 3.12.

## Core API (slice A owns; B and C code against this)

Times are float seconds on a simulation clock. Sizes are bytes.

```python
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
    custody_history: list[str]          # node ids, in order, source first
    hops: int = 0

    @property
    def size(self) -> int               # len(payload) + HEADER_BYTES
    def is_expired(self, now: float) -> bool       # now >= expires_at
    def remaining(self, now: float) -> float       # max(0, expires_at - now)
    def fingerprint(self) -> str        # sha256 hex over id+source+dest+payload
    def to_dict(self) -> dict           # JSON-safe, payload base64
    @classmethod
    def from_dict(cls, d: dict) -> "Bundle"

HEADER_BYTES = 64   # modelled per-bundle wire overhead, in tidesync.bundle

class Node:
    def __init__(self, node_id: str, capacity_bytes: int = 10_000_000)
    node_id: str
    capacity_bytes: int
    def accept(self, bundle: Bundle, now: float) -> bool
        # False if expired, duplicate (already stored or in seen set),
        # or it does not fit after purging expired bundles.
        # On success: stored, id added to seen, custody_history appended
        # if this node is not already the last entry.
    def has(self, bundle_id: str) -> bool
    def get(self, bundle_id: str) -> Bundle | None
    def stored_ids(self) -> list[str]
    def used_bytes(self) -> int
    def purge_expired(self, now: float) -> list[str]   # ids removed
    def queue(self, now: float) -> list[Bundle]
        # stored, unexpired, ordered by queue_key
    def transfer_to(self, other: "Node", bundle_id: str, now: float) -> bool
        # Custody transfer: other.accept(...) first; only on success is the
        # bundle removed here and hops incremented. On refusal this node
        # keeps custody. Expired bundles never transfer (purged, False).
    def mark_delivered(self, bundle_id: str) -> Bundle | None
        # remove from store (destination reached), keep id in seen (dedupe)

@dataclass(frozen=True)
class TideWindow:
    peer_a: str
    peer_b: str
    start: float
    end: float
    rate_bps: float          # bytes per second during the window
    @property
    def duration(self) -> float
    @property
    def capacity_bytes(self) -> float   # duration * rate_bps
    def involves(self, node_id: str) -> bool
    def other(self, node_id: str) -> str
    def is_open(self, now: float) -> bool   # start <= now < end

class ContactPlan:
    def __init__(self, windows: list[TideWindow])
    def windows_for(self, node_id: str) -> list[TideWindow]  # sorted by start
    def next_window(self, node_id: str, after: float) -> TideWindow | None
    def windows_between(self, a: str, b: str) -> list[TideWindow]

def queue_key(bundle: Bundle) -> tuple
    # (-priority, expires_at, created_at, bundle_id):
    # urgent first, then earliest expiry — priority by expiry.

def plan_transfers(node: Node, peer_id: str, window: TideWindow,
                   now: float) -> list[str]
    # Bundle ids to send during this window, in queue order, whose total
    # size fits window.capacity_bytes. Bundles destined for peer_id are
    # planned before relay bundles (destination-first), each group in
    # queue order. Expired bundles are never planned.
```

Invariants slice A must test: custody is never lost on refusal; expired
bundles are never accepted, planned, or transferred; duplicates are refused
by id even after delivery (seen set); queue order is priority-then-expiry;
plan never exceeds window capacity; to_dict/from_dict round-trips exactly.

## Simulation + benchmark (slice B owns)

Deterministic, seeded. Line/ferry topologies over synthetic contact patterns,
labelled synthetic in code, results, README and demo:

- `satellite`: neighbour windows every 5400 s, 600 s open, phase-offset per hop.
- `rural`: one 3600 s window per 86400 s day per hop, phase-offset.
- `ship`: a ferry node physically carries bundles between two ports
  (windows alternate port A / port B).

Contenders, identical bundles, identical contact patterns, identical expiry:

- `tide`: store-carry-forward with custody transfer + priority-by-expiry
  planning (`plan_transfers`) at every window.
- `naive`: relays do not store; a bundle must traverse every hop inside
  overlapping windows in a single attempt, otherwise the attempt fails and
  the source retries at the next opportunity until expiry. Every attempt's
  transmitted bytes (payload + HEADER_BYTES per hop traversed) are counted.

Metrics per scenario × contender: bundles sent, delivered, delivery rate,
mean + p95 latency of delivered (s), total bytes transmitted, bytes per
delivered bundle, expired undelivered. `bench/results.json` schema:

```json
{"seed": 42, "synthetic": true, "generated_by": "bench/benchmark.py",
 "scenarios": {"satellite": {"tide": {...metrics}, "naive": {...metrics}}, ...}}
```

CLI: `bin/tide demo|bench|sim [--scenario NAME]`, exit codes 0/2/1
(ok / usage-or-refusal / error). `demo` prints a small readable run;
`bench` writes + prints results; `sim` prints one scenario summary.

## Demo (slice C owns)

Self-contained `web/` page, zero external resources: animated tides carrying
bundles between nodes (shore → satellite/ferry → shore), windows opening and
closing, custody changing hands, expiry countdowns, expired bundles fading.
Scenario selector (satellite/rural/ship), play/pause, speed control, stats
panel. Fetches `../bench/results.json` when available and falls back to
embedded numbers that must match the committed results after integration.
Loading state first; status in words, not colour alone; keyboard support;
`prefers-reduced-motion` respected. Labelled: simulation, synthetic contact
patterns.

## SPEC.md (slice C owns)

RFC-style, explicitly not an IETF document: bundle format (field table),
custody transfer handshake (OFFER / ACCEPT / REFUSE / CUSTODY_ACK), tide
scheduling from a contact plan, priority-by-expiry queueing, expiry + dedupe
rules, security considerations (no authentication or encryption in the
reference implementation; custody is cooperative, not enforced), honest
limits, relationship to Bundle Protocol (RFC 9171) stated accurately —
inspired by DTN concepts, not compliant, not interoperable.

## Rules for every slice

- Branch per slice (`slice-a-core`, `slice-b-sim`, `slice-c-spec-demo`),
  PR per slice, merged only after green CI (3.10 + 3.12).
- Real issues/PRs only. No backdating. No credentials read/printed/committed.
- Honest numbers only; synthetic workloads labelled synthetic.
- Never touch Geltrax69.
