# Tide Sync Protocol Specification

```text
Tide Sync contributors                                          December 2026
Connections slate 2

        Tide Sync: Delay-Tolerant Sync over Predicted Contact Windows
```

## Status of This Memo

This document is an RFC-style specification written for the Tide Sync
reference implementation and simulation. **It is not an IETF document.** It
has not been published by the Internet Engineering Task Force, has not gone
through IETF review or consensus, is not an RFC, and carries no IETF status
of any kind. The layout borrows RFC conventions (numbered sections, a
requirements-language section, security considerations) purely for
readability.

Distribution of this memo is unlimited. The reference implementation is
released under the MIT licence (see `LICENSE`).

## Abstract

Tide Sync is a store-carry-forward protocol for intermittent links:
satellite passes, rural links that come up once a day, ships that physically
carry data between ports. Data travels in self-describing *bundles*. A bundle
is held by exactly one custodian at a time. Custody moves only when the next
node explicitly accepts it during a predicted contact window (a *tide
window*), so a bundle is never silently dropped between nodes. When a window
opens, the custodian plans what to send from a contact plan: bundles destined
for the peer first, then relay bundles, each group ordered by priority class
and then by earliest expiry. Bundles that outlive their expiry are purged,
never transferred, and duplicates are refused by identifier even after
delivery.

This is a simulation and reference implementation. Contact patterns used by
the benchmark and demo are synthetic and are labelled synthetic wherever
numbers are shown. It is not a production delay-tolerant networking stack.

## Table of Contents

1. Introduction
2. Requirements Language
3. Terminology
4. Bundle Format
5. Node State
6. Custody Transfer Handshake
7. Tide Scheduling from a Contact Plan
8. Queueing and Priority Classes
9. Expiry Rules
10. Deduplication Rules
11. Worked Example
12. Security Considerations
13. Honest Limits
14. Relationship to the Bundle Protocol (RFC 9171)
15. References

## 1. Introduction

Many real links are not always on. A low-earth-orbit satellite is overhead
for minutes at a time. A rural clinic may have connectivity for an hour a
day. A ship has no link at all while at sea, but it physically moves between
two ports that do. In all three cases the useful question is not "how do I
keep a connection open?" but "who holds the data while there is no link, and
when is the next chance to hand it on?"

Tide Sync answers with three ideas:

- **Store-carry-forward.** Intermediate nodes store bundles, carry them
  through periods with no connectivity (in the ship case, literally carry
  them), and forward them when a link appears.
- **Predicted tide windows.** Contacts are described in advance by a contact
  plan: a list of windows, each naming two peers, a start and end time, and
  a transfer rate. Scheduling is planning against that list, not reacting to
  link-up events alone.
- **Custody transfer.** At any moment exactly one node is responsible for a
  bundle. That responsibility — custody — moves only on explicit acceptance
  by the next node (Section 6). A refusal, a full store, or a closed window
  leaves custody where it was. Nothing falls into the gap between nodes.

The companion contract (`CONTRACT.md`) fixes the reference API; this
document specifies the protocol those types implement.

## 2. Requirements Language

The key words "MUST", "MUST NOT", "REQUIRED", "SHALL", "SHALL NOT",
"SHOULD", "SHOULD NOT", "RECOMMENDED", "MAY", and "OPTIONAL" in this
document are to be interpreted as described in RFC 2119. They describe the
behaviour of a conforming Tide Sync implementation, not any IETF standard:
this document is not an IETF document (see Status of This Memo).

## 3. Terminology

- **Bundle.** The unit of data transfer: a payload plus the metadata in
  Section 4. Bundles are transferred whole; there is no fragmentation.
- **Node.** A participant that can store bundles and exchange them during
  tide windows. Identified by a string node id (for example `shore-a`,
  `sat-1`, `ferry`).
- **Custodian / custody.** The node currently responsible for a bundle.
  Custody is an obligation to store the bundle and attempt onward transfer
  or delivery until expiry. Exactly one node holds custody of a bundle at a
  time (except transiently during the handshake in Section 6, where the
  sender remains custodian until acceptance).
- **Tide window.** A predicted interval during which two named peers can
  communicate, with an assumed transfer rate. Modelled by `TideWindow`.
- **Contact plan.** The full list of known tide windows (`ContactPlan`).
  Plans are inputs to the simulation; how a real deployment would learn or
  distribute a plan is out of scope (Section 13).
- **Relay.** A node that holds custody of a bundle destined elsewhere.
- **Ferry.** A relay whose movement creates the windows: it docks at one
  port, travels, and docks at the other.
- **Seen set.** The set of bundle ids a node has ever accepted, including
  bundles since delivered or forwarded. The basis of deduplication
  (Section 10).
- **Simulation clock.** All times are float seconds on a simulation clock.
  There is no wall-clock, timezone, or clock-synchronisation model.
- **Synthetic contact pattern.** A generated schedule of windows used by the
  benchmark and demo. Synthetic patterns are labelled synthetic wherever
  numbers derived from them are shown; they are not measurements of any
  real satellite, rural link, or ship route.

## 4. Bundle Format

A bundle is a record with the following fields. The reference implementation
models it as the `Bundle` dataclass in `tidesync/bundle.py`; the JSON form
(`to_dict` / `from_dict`) carries the same fields with the payload
base64-encoded.

| Field             | Type            | Meaning |
|-------------------|-----------------|---------|
| `bundle_id`       | string          | Unique identifier for the bundle. The deduplication key (Section 10). Senders MUST NOT reuse an id for different content; receivers treat a repeated id as a duplicate regardless of content. |
| `source`          | string          | Node id of the original sender. |
| `destination`     | string          | Node id of the final recipient. Delivery is complete when custody reaches this node and it marks the bundle delivered. |
| `payload`         | bytes           | The application data. Opaque to Tide Sync: never inspected, routed on, or transformed. Base64-encoded in the JSON form. |
| `created_at`      | float (seconds) | Creation time on the simulation clock. Used as a queue-order tiebreaker (Section 8). |
| `expires_at`      | float (seconds) | Expiry time on the simulation clock. The bundle is expired when `now >= expires_at` (Section 9). |
| `priority`        | `Priority`      | Priority class: `BULK` (0), `NORMAL` (1), or `URGENT` (2). Defaults to `NORMAL`. See Section 8. |
| `custody_history` | list of string  | Node ids that have held custody, in order, source first. Appended on each acceptance by a node that is not already the last entry. This is an audit trail, not a routing instruction. |
| `hops`            | integer         | Number of completed custody transfers. Incremented by the sender when a transfer succeeds. Defaults to 0. |

### 4.1. Size and wire overhead

The modelled on-the-wire size of a bundle is:

```text
size = len(payload) + HEADER_BYTES
```

where `HEADER_BYTES = 64` is a fixed per-bundle overhead constant defined in
`tidesync/bundle.py`. It is a modelling assumption, not a measured header:
the reference implementation defines no binary wire encoding, so 64 bytes
stands in for whatever framing, identifiers, timestamps, and custody
metadata a real encoding would carry. All capacity accounting — node store
capacity (Section 5) and tide-window capacity (Section 7) — uses `size`,
never the bare payload length, so small bundles are not treated as free.

### 4.2. Fingerprint

`fingerprint()` is the SHA-256 hex digest over the bundle id, source,
destination, and payload. It identifies bundle *content* for diagnostics and
tests. It is not a signature: anyone can compute it, it authenticates
nothing, and it MUST NOT be treated as proof of origin (Section 12).

### 4.3. Serialisation

`to_dict()` produces a JSON-safe dictionary (payload base64-encoded) and
`from_dict()` reconstructs the bundle. The round trip is exact: every field
in the table above, including `custody_history`, `hops`, and `priority`,
survives serialisation unchanged. This JSON form is a convenience for tests
and tooling, not a specified wire format; two implementations that both
speak this JSON are not thereby interoperable in any stronger sense
(Section 14).

## 5. Node State

Each node (`Node` in `tidesync/node.py`) holds:

- `node_id` — its string identifier.
- `capacity_bytes` — maximum total stored size (sum of bundle `size`,
  Section 4.1). Defaults to 10,000,000 bytes.
- A **store** of bundles it currently holds custody of.
- A **seen set** of every bundle id it has ever accepted.

A node accepts a bundle (`accept(bundle, now)`) only if all of the
following hold; otherwise it refuses and its state is unchanged:

1. The bundle is not expired at `now` (Section 9).
2. The bundle id is neither currently stored nor in the seen set
   (Section 10).
3. The bundle fits: after purging expired bundles from the store, the
   stored total plus the bundle's `size` does not exceed `capacity_bytes`.

On acceptance the bundle is stored, its id is added to the seen set, and
the node's id is appended to `custody_history` if it is not already the last
entry (so a node re-accepting its own bundle does not duplicate itself in
the history).

`mark_delivered(bundle_id)` removes a bundle from the store when the
destination is reached but deliberately keeps its id in the seen set, so a
late duplicate copy arriving afterwards is still refused.

## 6. Custody Transfer Handshake

Custody moves through a four-message handshake. In the reference
implementation the handshake is modelled in-process by
`Node.transfer_to(other, bundle_id, now)`, which performs the steps below
atomically; the message names specify the logical exchange a networked
implementation would perform.

```text
   Custodian (sender)                     Next node (receiver)
          |                                        |
          |  OFFER(bundle_id, size, expires_at,    |
          |        priority, destination)          |
          | -------------------------------------> |
          |                                        |  checks: expired?
          |                                        |  duplicate? fits?
          |            ACCEPT(bundle_id)           |
          | <------------------------------------- |   (all checks pass)
          |            -- or --                    |
          |            REFUSE(bundle_id, reason)   |
          | <------------------------------------- |   (any check fails)
          |                                        |
          |  [on ACCEPT: bundle bytes transferred, |
          |   receiver stores it, adds id to seen, |
          |   appends itself to custody_history]   |
          |                                        |
          |         CUSTODY_ACK(bundle_id)         |
          | <------------------------------------- |
          |                                        |
   [on CUSTODY_ACK: sender removes bundle,       |
    increments hops, custody has moved]          |
```

### 6.1. Messages

- **OFFER** — the custodian proposes a transfer, naming the bundle and the
  metadata the receiver needs to decide: size, expiry, priority, and
  destination. Sending an OFFER does not move custody and does not oblige
  the receiver to do anything.
- **ACCEPT** — the receiver agrees to take custody. It MUST send ACCEPT only
  if the acceptance checks of Section 5 pass (unexpired, not a duplicate,
  fits in capacity after purging expired bundles).
- **REFUSE** — the receiver declines. Reasons include `expired`,
  `duplicate`, and `no-capacity`. A REFUSE is a normal outcome, not an
  error: the sender keeps custody and may offer the bundle again at a later
  window or to a different peer.
- **CUSTODY_ACK** — after ACCEPT and receipt of the bundle, the receiver
  confirms it now holds custody. Only on CUSTODY_ACK does the sender remove
  the bundle from its store and increment `hops`.

### 6.2. State rules

The following rules are the heart of the protocol. A conforming
implementation MUST preserve all of them:

1. **Custody moves only on ACCEPT** (completed by CUSTODY_ACK). Until then
   the sender remains the custodian and MUST retain its copy.
2. **Refusal keeps custody.** On REFUSE — for any reason, including the
   receiver being full or already having seen the bundle — the sender keeps
   the bundle, unchanged, and remains responsible for it. Custody is never
   lost on refusal.
3. **No silent drop.** A custodian MUST NOT delete a bundle merely because
   it offered it, because a window closed mid-handshake, or because a
   transfer attempt failed. The only ways a bundle leaves a store are:
   completed custody transfer, delivery at the destination
   (`mark_delivered`), and expiry purge (Section 9).
4. **Expired bundles never transfer.** If the bundle is expired at offer
   time, the sender purges it and reports failure without offering; the
   receiver MUST refuse an expired bundle if one is offered anyway.
5. **Duplicates are refused by id.** If the receiver's seen set already
   contains the bundle id — including because it previously held and
   delivered or forwarded that bundle — it MUST REFUSE with reason
   `duplicate`. Deduplication is by `bundle_id` alone, not by content
   (Section 10).
6. **History is appended by the receiver.** On acceptance the receiver
   appends its own id to `custody_history` (unless already last), so the
   history always ends with the current custodian.
7. **Hops count completed transfers.** `hops` is incremented once per
   completed transfer, by the sender, after CUSTODY_ACK. Refused or expired
   attempts do not increment it.

Because the sender deletes its copy only after the receiver has stored the
bundle, there is a brief interval where two copies exist. That is safe:
deduplication by id (rule 5) ensures the bundle cannot be accepted twice by
the same node, and custody — the obligation — is unambiguous throughout,
resting with the sender until CUSTODY_ACK.

## 7. Tide Scheduling from a Contact Plan

### 7.1. Tide windows

A `TideWindow` is an immutable record:

| Field      | Type            | Meaning |
|------------|-----------------|---------|
| `peer_a`   | string          | One endpoint node id. |
| `peer_b`   | string          | The other endpoint node id. |
| `start`    | float (seconds) | Window opens at this simulation time. |
| `end`      | float (seconds) | Window closes at this simulation time. |
| `rate_bps` | float           | Transfer rate in **bytes per second** during the window (despite the historical `bps` suffix, the unit is bytes, and capacity arithmetic depends on it). |

Derived values: `duration = end - start`;
`capacity_bytes = duration * rate_bps`;
`is_open(now)` is true exactly when `start <= now < end` (start-inclusive,
end-exclusive, so back-to-back windows do not overlap). Windows are
bidirectional in the model: either peer may offer bundles to the other
during the window, subject to the same capacity.

### 7.2. Contact plans

A `ContactPlan` is the list of all known windows. It answers three
questions, each returning windows sorted by start time:

- `windows_for(node_id)` — every window involving a node.
- `next_window(node_id, after)` — the next window for a node after a time,
  or `None` if the plan has none. `None` is a real answer: a bundle whose
  custodian has no future window will sit in the store until it expires.
- `windows_between(a, b)` — windows for a specific pair, in either order.

### 7.3. Planning a window

When a window between custodian and peer opens, the custodian computes a
transfer plan with `plan_transfers(node, peer_id, window, now)`:

1. Take the node's queue: stored, unexpired bundles in queue order
   (Section 8). Expired bundles are never planned.
2. **Destination-first:** bundles whose `destination` is the peer are
   planned before relay bundles (bundles the peer would merely carry
   onward). Delivering now beats relaying, because a delivered bundle
   leaves the system and can no longer expire in transit. Each group keeps
   queue order internally.
3. Walk the resulting order, selecting a bundle only if its full `size`
   (payload + `HEADER_BYTES`) fits in the window's remaining
   `capacity_bytes`. A bundle that does not fit is skipped for this window
   — it stays in the store with custody unchanged — and planning continues
   with smaller bundles behind it.
4. The plan is a list of bundle ids in send order. Its total size never
   exceeds `capacity_bytes`.

Planning is not transfer: each planned bundle still goes through the
Section 6 handshake, and the receiver may REFUSE (for example, if its store
filled since planning). Refused bundles keep their custodian and are simply
re-planned at the next window. A plan computed for a window that has since
closed MUST NOT be executed against a later window without recomputation,
because expiry and queue order may have changed.

### 7.4. Reference contact patterns (synthetic)

The benchmark and demo use three synthetic patterns. They are illustrative
schedules, not observations:

- **satellite** — neighbour windows every 5400 s, open for 600 s,
  phase-offset per hop, so a bundle typically waits at each relay for the
  next pass.
- **rural** — one 3600 s window per 86400 s day per hop, phase-offset.
  Expiry settings that work for satellite can be fatal here; that contrast
  is the point of the scenario.
- **ship** — a ferry node alternates windows with port A and port B,
  physically carrying bundles between them. There is no window in which
  both ports can talk; the ferry's store *is* the link.

## 8. Queueing and Priority Classes

Three priority classes exist:

| Class    | Value | Intended use |
|----------|-------|--------------|
| `BULK`   | 0     | Delay-tolerant bulk data; first to be left behind when a window is too small. |
| `NORMAL` | 1     | Default. Ordinary sync traffic. |
| `URGENT` | 2     | Time-critical traffic that should jump the queue at every window. |

Within a node, the send queue is ordered by `queue_key`:

```text
queue_key(bundle) = (-priority, expires_at, created_at, bundle_id)
```

That is: higher priority class first; within a class, **earliest expiry
first** (priority by expiry — the bundle closest to dying goes first);
then earliest creation; then bundle id, so the order is total and
deterministic. The same key orders both groups in destination-first
planning (Section 7.3).

Priority is advisory scheduling input, not a guarantee: an URGENT bundle
still waits for a window, still needs the receiver to ACCEPT, and still
expires. Nothing in the protocol pre-empts a transfer already in progress,
and there is no admission control preventing every sender from marking
everything URGENT (Section 12).

## 9. Expiry Rules

1. A bundle is expired exactly when `now >= expires_at`.
   `remaining(now) = max(0, expires_at - now)` is its time to live.
2. Expired bundles MUST NOT be accepted (Section 5), planned
   (Section 7.3), or transferred (Section 6.2 rule 4).
3. `purge_expired(now)` removes all expired bundles from a store and
   returns their ids. Purging also happens implicitly inside `accept`
   before the capacity check, so dead bundles never block live ones.
4. Expiry is final. An expired bundle is not revived, extended, or
   re-offered; if the data still matters, the source creates a new bundle
   with a new id and a new expiry.
5. Expiry of an undelivered bundle is a normal, counted outcome
   (`expired undelivered` in the benchmark), not an error. Choosing
   `expires_at` is choosing how many tide windows a bundle may wait for;
   too short an expiry on a sparse pattern (rural, Section 7.4) guarantees
   loss no scheduling can prevent.
6. The seen set is not purged on expiry: a node that once accepted a bundle
   id refuses that id forever (Section 10), even after the bundle expired
   in its store.

## 10. Deduplication Rules

1. Deduplication is by `bundle_id` alone. Content, source, and fingerprint
   are irrelevant: a second bundle reusing an id is a duplicate even if its
   payload differs, and senders MUST NOT reuse ids (Section 4).
2. Each node keeps a seen set of every id it has ever accepted. Acceptance
   adds the id; nothing removes it — not forwarding, not delivery
   (`mark_delivered` keeps the id), not expiry purge.
3. A node MUST refuse a bundle whose id is stored or in its seen set. This
   makes re-offers safe: if a CUSTODY_ACK is lost and the sender offers the
   bundle again, the receiver refuses as `duplicate` and the sender learns
   custody already moved, rather than the bundle being stored twice.
4. Deduplication is per-node, not global. Two different relays may each
   accept a copy of the same bundle if it is offered to both; the protocol
   has no mechanism to recall copies or to prove a bundle exists in only
   one store. Custody discipline (Section 6) is what normally prevents
   copies from multiplying.

## 11. Worked Example

A ship scenario, abbreviated. Times are simulation seconds.

```text
t=0      shore-a creates bundle b-1 (destination shore-b,
         expires_at=200000, priority NORMAL).
         custody_history=[shore-a], hops=0. Custodian: shore-a.

t=3600   Window shore-a <-> ferry opens. plan_transfers puts b-1 first
         (only bundle). OFFER -> ACCEPT -> CUSTODY_ACK.
         custody_history=[shore-a, ferry], hops=1. Custodian: ferry.
         shore-a's store no longer holds b-1; its seen set keeps "b-1".

t=40000  Ferry at sea. No window involves ferry. b-1 sits in the ferry's
         store; remaining() counts down. Nobody else can move it.

t=86400  Window ferry <-> shore-b opens. b-1 is destined for the peer, so
         destination-first planning puts it ahead of any relay bundles.
         OFFER -> ACCEPT -> CUSTODY_ACK. hops=2.
         custody_history=[shore-a, ferry, shore-b].

         shore-b calls mark_delivered("b-1"): removed from store, id kept
         in seen set. If a stray copy of b-1 is offered later, shore-b
         REFUSEs it as duplicate.
```

Had the ferry's store been full at t=3600, it would have replied
REFUSE(no-capacity), shore-a would have kept custody, and b-1 would have
been re-planned at the ferry's next docking — delayed, not lost.

## 12. Security Considerations

The reference implementation provides **no authentication and no
encryption**, and custody is **cooperative, not enforced**. This section
states the consequences plainly so nobody mistakes the simulation for a
secure protocol.

- **No authentication.** Node ids, bundle sources, and custody history are
  unauthenticated strings. Any participant can claim any identity, forge a
  `custody_history`, or invent a bundle with someone else's `source`.
  `fingerprint()` (Section 4.2) detects accidental corruption at best; it
  is keyless and proves nothing about origin.
- **No encryption or integrity protection.** Payloads are opaque bytes
  carried in the clear. Every custodian and relay can read, copy, modify,
  or drop them. Modification is undetectable within the protocol.
- **Custody is cooperative, not enforced.** ACCEPT is a promise, not a
  proof. A node can accept custody and then delete, hoard, or selectively
  forward bundles; the sender, having deleted its copy on CUSTODY_ACK, has
  no recourse and no way even to detect the loss except end-to-end absence
  of delivery. There are no custody receipts, audits, or penalties.
- **Spoofing.** Because ids are unauthenticated, an attacker can offer
  bundles impersonating a trusted source, or impersonate a peer during a
  window to collect bundles destined elsewhere. Destination-first planning
  (Section 7.3) makes a spoofed destination especially attractive: bundles
  for the claimed peer are planned first.
- **Flooding and resource exhaustion.** Store capacity and window capacity
  are finite. An attacker (or a buggy peer) can fill a relay's store with
  junk bundles — especially long-lived URGENT ones, since priority is
  self-declared and expiry is sender-chosen — causing legitimate bundles to
  be REFUSEd for no-capacity and to expire waiting. There is no rate
  limiting, quota, proof of work, or priority policing.
- **Replay.** Deduplication by id stops exact replays at nodes that have
  seen the id, but an attacker can replay payload content under fresh ids
  indefinitely; nothing binds content to an authorised sender.
- **Contact-plan trust.** Scheduling trusts the plan completely. A false
  plan wastes windows or strands bundles until expiry; the protocol has no
  way to verify predicted contacts.
- **Privacy.** `custody_history`, source, destination, sizes, and timings
  are visible to every relay, revealing who communicates with whom, how
  much, and how urgently, even if a future version encrypted payloads.

A production design would need, at minimum, authenticated node identities,
signed bundles, payload encryption to the destination, custody receipts,
and admission control. None of that exists here, and none should be
inferred from the handshake's shape.

## 13. Honest Limits

- **Simulation, not a stack.** There is no socket, radio, or wire encoding.
  Transfers are modelled in-process on a simulation clock; real link
  behaviour (loss, corruption, partial transfers, asymmetric rates,
  clock drift) is absent.
- **Synthetic contact patterns.** Satellite, rural, and ship schedules in
  the benchmark and demo are generated, labelled synthetic, and tuned to
  illustrate the mechanism. Delivery rates and latencies derived from them
  say nothing about any real route, orbit, or network.
- **Perfect prediction.** The contact plan is assumed correct and known to
  everyone in advance. Missed windows, weather, and schedule slip — the
  normal texture of intermittent links — are not modelled.
- **Whole bundles only.** No fragmentation: a bundle larger than a window's
  capacity can never cross that window, and a bundle larger than a node's
  store can never be accepted there.
- **Single custodian, single copy.** Custody discipline means one copy
  exists at a time (Section 6.2). That is simple and loss-free on refusal,
  but if the custodian fails permanently, the bundle is gone. There is no
  replication, erasure coding, or recovery.
- **Unbounded seen sets.** Deduplication state grows forever (Section 10).
  Fine for a simulation; a real deployment would need id expiry or
  summarisation, which would weaken the duplicate guarantee.
- **No routing.** Planning chooses what to send to the peer in front of
  you; it does not compute paths. Multi-hop progress relies on the contact
  pattern eventually carrying bundles the right way, as in the line/ferry
  topologies of the benchmark.
- **Modelled overhead.** `HEADER_BYTES = 64` is an assumption (Section 4.1),
  and window capacity assumes the full rate is usable for the full window.
  Real overheads would lower every number.

## 14. Relationship to the Bundle Protocol (RFC 9171)

Tide Sync is **inspired by delay-tolerant networking (DTN) concepts** —
store-carry-forward, custody, bundle lifetimes, contact-based forwarding —
that the Bundle Protocol, RFC 9171 (Bundle Protocol Version 7), also
embodies. That inspiration is where the relationship ends:

- Tide Sync is **not compliant** with RFC 9171. It implements none of that
  specification's bundle format, block structure, endpoint identifiers,
  convergence layers, or security mechanisms (the latter live in BPSec,
  RFC 9172).
- Tide Sync is **not interoperable** with Bundle Protocol implementations.
  A Tide Sync bundle cannot be sent to, received by, or forwarded through a
  BPv7 node, and vice versa. There is no gateway, mapping, or wire format
  in common.
- Terminology overlap ("bundle", "custody") reflects shared DTN ancestry,
  not shared semantics in detail. For example, custody transfer as defined
  in Section 6 is Tide Sync's own handshake, not the custody mechanisms
  discussed in DTN literature or earlier Bundle Protocol versions.
- Nothing in this document should be read as a profile, subset, extension,
  or alternative encoding of RFC 9171, and no claim of conformance to any
  IETF specification is made. As stated in the Status of This Memo, this is
  not an IETF document.

Readers who need production DTN should use a real Bundle Protocol
implementation. Readers who want to understand *why* store-carry-forward
with custody beats naive end-to-end attempts on intermittent links can run
this simulation and read its benchmark.

## 15. References

- RFC 9171, "Bundle Protocol Version 7" — the production DTN bundle
  protocol. Cited for contrast in Section 14; not implemented here.
- RFC 9172, "Bundle Protocol Security (BPSec)" — cited in Section 14.
- RFC 2119, "Key words for use in RFCs to Indicate Requirement Levels" —
  requirements language used in Section 2.
- `CONTRACT.md` in this repository — the binding design contract for the
  reference implementation, benchmark, and demo.
- `bench/results.json` in this repository — synthetic benchmark results
  (generated by `bench/benchmark.py`, labelled synthetic).
