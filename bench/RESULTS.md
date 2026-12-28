# PC-Hotspot on Windows, 28 December 2026

AMD Ryzen 7 9700X (8 cores, 16 logical processors), CPython 3.14.2 isolated mode,
Blood 0.0.26 (#2be6ca2d, store #33f2e756), engine e9a85be. Each cell shows
the median [minimum–maximum] of five fresh processes. Ratios divide the two
medians. Higher throughput and lower working set are better.

| Metric | Blood | Python | Blood/Python |
|---|---:|---:|---:|
| Decisions/s | 1,102,520 [1,032,853–1,130,067] | 687,470 [673,955–690,861] | 1.604× |
| Decisions/s, indexed Python | 1,102,520 [1,032,853–1,130,067] | 1,056,468 [1,023,979–1,073,709] | 1.044× |
| Cached answers/s | 6,490,615 [5,174,636–6,899,725] | 1,280,244 [1,232,713–1,288,904] | 5.070× |
| ClientHello parses/s | 10,734,474 [8,882,801–11,586,411] | 489,057 [468,255–504,995] | 21.949× |
| Working set, bytes | 36,057,088 [35,934,208–36,175,872] | 123,731,968 [123,363,328–123,777,024] | 0.291× |

## What ran

- Each pair ran the stock Blood benchmark followed immediately by Python.
  Each timed loop did 1,000,000 operations on one thread. Feed loading, fixture
  reads, cache setup and process startup are outside the timers.
- Both loaded the same 13 cached files from `%ProgramData%\PC-Hotspot`
  (header timestamp 1798494803). The runner checked SHA-256 hashes after each
  pair. Python checked each parsed count against the cache header.
  Nine domain lists participate in name decisions. Four IP lists stay resident
  but never receive a name lookup.
- Both generated `n{seed}.example.com` inside the timer, starting at 12345
  and updating first with `seed * 48271 % 2147483647`. All names were allowed.
  This exercises misses, not a mix of real traffic. Python normalizes and
  validates ASCII names, then checks whole labels from most specific to least,
  breaking ties by feed order. Blood searches sorted lists and returns a full
  decision including SafeSearch. Python measures just the blocked bit for the
  default filtered policy with no overrides. Its IDNA handling is stdlib-specific.
- The extra Python loop uses one dictionary mapping each suffix to the first
  matching feed. It still generates and checks every name. The index is built
  after sampling memory, so the table gives no optimized memory figure.
- Both queried a warm one-entry cache for test.example A at age one second.
  Python checks the cache key, age, question and single compressed A record,
  copies the response, writes the ID and question and reduces TTL from 30 to 29.
  The 46-byte expected response passed a separate Blood resolver test and
  Python equality assertion. Blood handles general DNS replies.
- Both parsed `tests/curl-clienthello.bin` and checked `fixture.example`.
  Python walks the full extension list, including ECH detection, on a complete
  single record. Blood also supports fragmentation. Each process reported
  2,000,000 hits from DNS and TLS combined.
- RSS is current Windows working set in bytes with all feeds live, including
  runtime and allocator overhead. It excludes refresh peaks. Python retains
  sets of strings and lists of IP network objects. No sockets, packet diversion
  or live DNS requests enter these measurements.

## Background load

Two preliminary batches saw CPU spikes of 71% and 83%. For the reported batch
the runner sampled total CPU about once per second, including benchmark work,
and repeated both processes if any sample exceeded 45%. The first pair peaked
at 100% and was discarded. The next five averaged 24.5%, 24.2%, 26.6%, 20.8%
and 20.6% respectively, peaking at 44.7% overall. The PC was shared, with
iani-node and QEMU active at preflight. Short bursts can escape sampling.
The indexed decision ranges overlap, so the small median gap is inconclusive.

## What the old app did

[app.py](../app.py#L483) sampled tcpdump output, reconstructed IPv4/TCP packets
from hex and extracted SNI for display, returning at the first server-name
extension. It parsed DNS query text for logging and described DNS redirection
to Tor DNSPort. It had no comparable DNS resolver/cache or 13-feed decision
engine. These are new Python microbenchmarks, not measured speedups over
the old app, end-to-end hotspot throughput or a language-only comparison.

## Reproduce

From the repository root on Windows with the Blood toolchain configured as
in [engine verification](../notes/engine-verification.md) and all feeds cached:

```powershell
blood build -o build\pc-hotspot.exe
.\bench\run.ps1 -DataDir "$env:ProgramData\PC-Hotspot"
```

To independently verify the DNS constant, copy `bench/python/sample_tests.blood`
into `src` in a disposable copy of the engine and run
`blood test -k "benchmark cached sample"`. The timed binary needs no changes.
