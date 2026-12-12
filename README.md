# Tide Sync

Delay-tolerant sync for intermittent links — satellite passes, rural links,
ships. When the link is only sometimes there, don't retry and hope: store the
bundle, carry it, and hand it on when the next predicted **tide window**
opens. Custody changes hands only when the next node explicitly accepts, so a
bundle is never silently dropped between nodes. When window capacity is
scarce, **priority by expiry** decides what goes first.

> **Simulation + reference implementation.** Contact patterns are synthetic
> and labelled synthetic everywhere. This is not a production DTN stack, and
> it is not Bundle Protocol (RFC 9171) compliant or interoperable — it is
> inspired by DTN concepts (store-carry-forward, custody, expiry) and
> explores them in the small.

**Live demo:** https://geltraxgt.github.io/tide-sync/ — tides carrying
bundles shore → satellite/ferry → shore, windows opening and closing, custody
changing hands, expiries counting down.

![Tide Sync demo](docs/screenshots/demo.png)
![Tides carrying bundles](docs/screenshots/tides.gif)

## How it works

- **Bundles** (`tidesync/bundle.py`) — id, source, destination, payload,
  created/expires timestamps, priority class (BULK / NORMAL / URGENT),
  custody history, hop count. Modelled wire overhead is 64 bytes per bundle.
- **Nodes** (`tidesync/node.py`) — bounded storage, seen-set dedupe that
  survives delivery, expiry purging. `transfer_to` is custody transfer: the
  peer must accept first; on refusal (expired, duplicate, over capacity) the
  sender keeps custody. Custody is never lost in the gap.
- **Tide windows** (`tidesync/tide.py`) — a contact plan of predicted
  windows (peer pair, start, end, rate). `plan_transfers` fills a window's
  capacity destination-first, then relay bundles, each group ordered by
  priority class then earliest expiry. Expired bundles are never planned.
- **Specification** — [SPEC.md](SPEC.md), RFC-style (explicitly not an IETF
  document): bundle format, OFFER / ACCEPT / REFUSE / CUSTODY_ACK handshake,
  tide scheduling, expiry and dedupe rules, security considerations, honest
  limits, and an accurate account of the relationship to RFC 9171.
- **Design contract** — [CONTRACT.md](CONTRACT.md), the binding interface
  the three build slices coded against.

## Simulation benchmark

Deterministic, seed 42, synthetic contact patterns, offered load ≈1.1× window
capacity, mixed priorities and expiries (urgent small/short-lived, bulk
large/long-lived). Both contenders get identical bundles, patterns and
expiry; naive even uses the same priority-by-expiry order — its only handicap
is that **relays do not store**: a bundle must traverse every hop inside
overlapping windows in one attempt, otherwise the source retries until
expiry, and every traversed hop's bytes are counted.

| scenario (synthetic) | contender | delivered | delivery | mean latency | p95 latency | bytes / delivered | expired |
|---|---|---:|---:|---:|---:|---:|---:|
| satellite (300 bundles, 600 s window / 5400 s per hop) | **tide** | 232 | **77.3%** | 7.7 h | 29.9 h | **0.95 MB** | 68 |
| | naive retry | 178 | 59.3% | 4.0 h | 31.8 h | 1.08 MB | 122 |
| rural (75 bundles, 1 h window / day per hop) | **tide** | 63 | **84.0%** | 2.0 d | 6.1 d | **0.82 MB** | 12 |
| | naive retry | 44 | 58.7% | 0.8 d | 4.6 d | 1.10 MB | 31 |
| ship (110 bundles, ferry alternates ports daily) | **tide** | 107 | **97.3%** | 2.0 d | 4.6 d | 1.04 MB | 3 |
| | naive retry | 0 | 0% | — | — | — (79.5 MB wasted) | 110 |

Honest reading:

- **Store-carry-forward is the whole game when windows don't overlap.** The
  ferry is never at both ports at once, so naive retry delivers exactly
  nothing while burning 79.5 MB of attempts; custody on the ferry delivers
  97.3%.
- **Where windows do overlap, naive still loses on delivery and bytes** —
  retries re-send hops that already succeeded, and bulk bundles (the
  differentiator; urgent/normal deliver ~100% for both) expire waiting for a
  fully-overlapping path instead of progressing one tide at a time.
- **Naive's mean latency looks better where it delivers** (4.0 h vs 7.7 h
  satellite) because it only ever delivers the easy bundles. Tide's mean
  includes hard bundles that waited through several windows. Compare p95 and
  delivery rate, not mean alone.
- Offered load exceeds capacity by design, so nobody delivers everything:
  expiry is doing real triage, which is exactly what priority-by-expiry is
  for.

Reproduce: `python3 bench/benchmark.py` (writes `bench/results.json`).
Results are robust across seeds 1/7/42/123/2026 in the same ordering.

## Run it

```bash
git clone https://github.com/GeltraxGT/tide-sync.git
cd tide-sync
./bin/tide demo                 # small readable run
./bin/tide sim --scenario ship  # one scenario, both contenders
./bin/tide bench                # full benchmark, writes bench/results.json
python3 -m unittest discover -s tests -v
```

Python 3.10+ standard library only; no dependencies. Exit codes: 0 ok,
2 usage/refusal, 1 error.

## Honest limits

- Simulation, not a network: no sockets, no real contact prediction —
  windows are given, not forecast, and patterns are synthetic.
- Custody is cooperative, not enforced: no authentication, no encryption, no
  defence against a custodian that accepts and then drops. SPEC.md discusses
  spoofing, flooding and replay; the reference implementation solves none of
  them.
- Single-path routing in the simulation; no epidemic replication, no
  erasure coding, no congestion control beyond window capacity planning.
- Bundle sizes and rates are modelled, not measured from real links.

## Future work

Contact-plan prediction from observed windows; multi-copy strategies with a
replication budget; signed custody receipts; fragmentation for bundles larger
than one window; a second implementation against SPEC.md.

MIT licensed. Part of the connections slate — new ways of connecting, each
with a spec, a working implementation and an honest benchmark.
