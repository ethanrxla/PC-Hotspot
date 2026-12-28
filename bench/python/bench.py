"""Windows microbenchmarks for the inputs in src/bench.blood."""
import ctypes as ct
import ipaddress
import json
from pathlib import Path
import re
from struct import Struct
import sys
from time import perf_counter_ns

N = 1_000_000
DOMAINS = """hagezi-nsfw oisd-nsfw hagezi-bypass stevenblack-bigdargon
stevenblack-brijrajparmar27 stevenblack-clefspeare13 stevenblack-sinfonietta
stevenblack-sinfonietta-snuff stevenblack-tiuxo""".split()
NETWORKS = "x4b-datacenter x4b-vpn tor-exits hagezi-doh".split()
LABEL = r"(?!-)[a-z0-9_-]{1,63}(?<!-)"
VALID = re.compile(rf"{LABEL}(?:\.{LABEL})*").fullmatch


def normalize(raw):
    if not raw.isascii():
        raw = raw.encode("idna").decode("ascii")
    name = raw.lower().removesuffix(".")
    return name if len(name) <= 253 and VALID(name) else ""


def load(root, tag):
    path = root / (tag + ".list")
    networks = tag in NETWORKS
    entries = [] if networks else set()
    with path.open("rb") as stream:
        meta = json.loads(stream.readline())
        assert meta["name"] == tag and meta["bytes"] == path.stat().st_size - stream.tell()
        for row in stream:
            line = row.decode().partition("#")[0].strip()
            if not line or line.startswith(("!", "@@", "[")):
                continue
            if networks:
                try:
                    entries.append(ipaddress.ip_network(line, strict=False))
                except ValueError:
                    pass
                continue
            if line.startswith("||") and line.endswith("^"):
                words = [line[2:-1]]
            else:
                words = line.split()
                if len(words) > 1:
                    try:
                        ipaddress.ip_address(words.pop(0))
                    except ValueError:
                        continue
            for word in words:
                try:
                    name = normalize(word)
                except UnicodeError:
                    continue
                if "." not in name or name == "localhost.localdomain":
                    continue
                if name[-1].isdigit():
                    try:
                        ipaddress.IPv4Address(name)
                        continue
                    except ValueError:
                        pass
                entries.add(name)
    if len(entries) != meta["count"] or not entries:
        raise ValueError((tag, len(entries), meta["count"]))
    return entries


def category(host, feeds):
    while host:
        for tag, names in feeds:
            if host in names:
                return tag
        host = host.partition(".")[2]
    return ""


def indexed(host, index):
    while host:
        tag = index.get(host)
        if tag:
            return tag
        host = host.partition(".")[2]
    return ""


def decisions(lookup, rules):
    # Default filtered device, empty overrides. Only the blocked bit is consumed.
    hits = 0
    seed = 12345
    start = perf_counter_ns()
    for _ in range(N):
        seed = seed * 48271 % 2147483647
        host = normalize(f"n{seed}.example.com")
        if not host or host == "use-application-dns.net" or lookup(host, rules):
            hits += 1
    return rate(start), hits


QUERY = bytes.fromhex("1234 0100 0001 0000 0000 0000 0474657374 076578616d706c65 00 0001 0001")
# Verified with resolver_get in the Blood test beside this script.
EXPECTED = bytes.fromhex("1234 8180 0001 0001 0000 0000 0474657374 076578616d706c65 00 0001 0001"
                         " c00c 0001 0001 0000001d 0004 00000000")
HEADER = Struct("!6H")
RR = Struct("!HHHIH4s")
U16 = Struct("!H")
U32 = Struct("!I")


def cached(cache, q, target, now):
    ident, flags, name, kind, question = q
    if flags != 0x100:
        return None
    item = cache.get((name, kind, target))
    if item is None:
        return None
    saved, lifetime, wire = item
    age = (now - saved) // 1_000_000_000
    if not 0 <= age < lifetime:
        return None
    # Recheck the stored single-A reply, including question and compressed owner.
    _, flags, qd, an, ns, ar = HEADER.unpack_from(wire)
    pos = 12 + len(question)
    if (flags != 0x8180 or (qd, an, ns, ar) != (1, 1, 0, 0)
            or wire[12:pos].lower() != question.lower() or len(wire) != pos + RR.size):
        return None
    owner, rrtype, cls, ttl, size, _ = RR.unpack_from(wire, pos)
    if owner != 0xc00c or rrtype != kind or cls != 1 or size != 4 or ttl <= age:
        return None
    out = bytearray(wire)
    U16.pack_into(out, 0, ident)
    out[12:pos] = question
    U32.pack_into(out, pos + 6, ttl - age)
    return out


EXT = Struct("!HH")
SNI = Struct("!HBH")
PRINTABLE = re.compile(rb"[!-~]{1,253}").fullmatch


def inspect_tls(data):
    # Complete single-record ClientHello path used by the Schannel fixture.
    end = len(data)
    if (end < 44 or data[:2] != b"\x16\x03" or data[2] > 3
            or U16.unpack_from(data, 3)[0] != end - 5 or end > 16389
            or data[5:7] != b"\x01\x00" or U16.unpack_from(data, 7)[0] != end - 9):
        return None
    session = data[43]
    pos = 44 + session
    if session > 32 or pos + 2 > end:
        return None
    suites = U16.unpack_from(data, pos)[0]
    pos += 2 + suites
    if suites < 2 or suites % 2 or pos >= end or not data[pos]:
        return None
    pos += 1 + data[pos]
    if pos + 2 > end or U16.unpack_from(data, pos)[0] != end - pos - 2:
        return None
    pos += 2
    name = None
    ech = False
    while pos + 4 <= end:
        kind, size = EXT.unpack_from(data, pos)
        pos += 4
        if pos + size > end:
            return None
        if kind == 0xfe0d:
            ech = True
        if kind == 0:
            if name or size < 6:
                return None
            total, typ, length = SNI.unpack_from(data, pos)
            raw = data[pos + 5:pos + size]
            if total != size - 2 or typ or length != len(raw) or not PRINTABLE(raw):
                return None
            name = raw.decode("ascii")
        pos += size
    return (name, ech) if pos == end and name else None


def working_set():
    class Counters(ct.Structure):
        _fields_ = [("cb", ct.c_uint32), ("faults", ct.c_uint32),
                    ("peak", ct.c_size_t), ("working", ct.c_size_t),
                    ("other", ct.c_size_t * 6)]

    info = Counters()
    get = ct.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    get.argtypes = [ct.c_void_p, ct.POINTER(Counters), ct.c_uint32]
    if not get(ct.c_void_p(-1), ct.byref(info), ct.sizeof(info)):
        raise ct.WinError(ct.get_last_error())
    return info.working


def rate(start):
    return N * 1_000_000_000 // (perf_counter_ns() - start)


def main(root):
    feeds = [(tag, load(root, tag)) for tag in DOMAINS]
    networks = {tag: load(root, tag) for tag in NETWORKS}
    hello = Path("tests/curl-clienthello.bin").read_bytes()
    assert inspect_tls(hello)[0] == "fixture.example"
    ident, flags, *_ = HEADER.unpack_from(QUERY)
    question = QUERY[12:]
    kind = U16.unpack_from(question, len(question) - 4)[0]
    q = ident, flags, "test.example", kind, question
    wire = (HEADER.pack(ident, 0x8080 | flags, 1, 1, 0, 0) + question
            + RR.pack(0xc00c, kind, 1, 30, 4, bytes(4)))
    cache = {(q[2], kind, ""): (0, 30, wire)}
    assert cached(cache, q, "", 10**9) == EXPECTED
    assert cached(cache, q, "", 30 * 10**9) is None
    domains, blocked = decisions(category, feeds)
    hits = blocked
    start = perf_counter_ns()
    for _ in range(N):
        if cached(cache, q, "", 1_000_000_000) is not None:
            hits += 1
    answers = rate(start)
    start = perf_counter_ns()
    for _ in range(N):
        result = inspect_tls(hello)
        if result and result[0] == "fixture.example":
            hits += 1
    parses = rate(start)
    rss = working_set()
    assert hits == blocked + 2 * N and len(networks) == 4
    index = {}
    for tag, names in feeds:
        for name in names:
            index.setdefault(name, tag)
    optimized, check = decisions(indexed, index)
    assert blocked == check
    print(f"domains/s={domains} cache/s={answers} hellos/s={parses} rss_bytes={rss} "
          f"hits={hits} feeds=13 domain_feeds=9 indexed/s={optimized}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
