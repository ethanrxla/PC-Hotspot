#!/usr/bin/env python3
"""
TDD test suite for LocalSend multicast discovery on the lab WiFi hotspot.

Run as root: sudo python3 test_discovery.py

Tests progress from low-level (kernel routing) to high-level (actual UDP delivery).
A failing test pinpoints the exact layer where discovery breaks.
"""
import os
import re
import socket
import struct
import subprocess
import sys
import time
import threading

LAB_IF    = os.environ.get('LAB_IF') or 'wlp7s0'
LAB_GW    = os.environ.get('LAB_GW') or '10.42.0.1'
MCAST_GRP = '224.0.0.167'
MCAST_PORT = 53317
IGMP_HEX  = 'A70000E0'   # 224.0.0.167 in little-endian hex as seen in /proc/net/igmp

results: list[dict] = []


def record(name: str, passed: bool, detail: str):
    results.append({'name': name, 'pass': passed, 'detail': detail})
    status = '\033[92mPASS\033[0m' if passed else '\033[91mFAIL\033[0m'
    print(f'  [{status}] {name}: {detail}')


def sh(cmd: str) -> tuple[str, int]:
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    return (r.stdout + r.stderr).strip(), r.returncode


# ── Test 1: Multicast route ────────────────────────────────────────────────────
def test_route_set():
    out, _ = sh(f'ip route get {MCAST_GRP} 2>/dev/null')
    passed = f'dev {LAB_IF}' in out
    record('test_route_set', passed,
           f'224.0.0.167 → {LAB_IF}' if passed else f'routes via wrong iface: {out[:80]}')


# ── Test 2: IGMP membership on wlp7s0 ─────────────────────────────────────────
def test_igmp_joined():
    igmp = open('/proc/net/igmp').read()
    # Find wlp7s0 section and check if IGMP_HEX appears in it
    in_section = False
    found = False
    for line in igmp.splitlines():
        if LAB_IF in line:
            in_section = True
        elif re.match(r'^\d+\s+\w', line):
            in_section = False
        if in_section and IGMP_HEX in line:
            found = True
            break
    record('test_igmp_joined', found,
           f'{MCAST_GRP} joined on {LAB_IF}' if found else f'{MCAST_GRP} NOT in IGMP table for {LAB_IF}')


# ── Test 3: LocalSend UDP socket bound ────────────────────────────────────────
def test_localsend_udp():
    # `ss -uan` lists sockets regardless of privilege; `-p` (owner) needs root, so
    # query owner separately and don't let its absence fail the existence check.
    out, _ = sh('ss -uan 2>/dev/null')
    lines = [l for l in out.splitlines() if f':{MCAST_PORT}' in l]
    owner, _ = sh(f'ss -uanp 2>/dev/null | grep ":{MCAST_PORT}" | grep -o "users:(([^)]*" | head -1')
    passed = bool(lines)
    record('test_localsend_udp', passed,
           f'UDP {MCAST_PORT} bound ({len(lines)} sockets){" " + owner if owner else ""}' if passed
           else f'No UDP socket on {MCAST_PORT} — LocalSend cannot receive discovery packets')


# ── Test 4: wlp7s0 multicast RX counter ───────────────────────────────────────
def test_multicast_rx():
    for line in open('/proc/net/dev'):
        if LAB_IF in line:
            parts = line.split()
            # /proc/net/dev columns: iface | rx_bytes pkts errs drop fifo frame compressed mcast |...
            # mcast is at index 8 (0-based after splitting 'iface:' prefix away)
            try:
                stats = line.split(':')[1].split()
                mcast_rx = int(stats[7])
            except (IndexError, ValueError):
                mcast_rx = -1
            passed = mcast_rx > 0
            record('test_multicast_rx', passed,
                   f'{LAB_IF} multicast_rx={mcast_rx}' if passed
                   else f'{LAB_IF} multicast_rx={mcast_rx} — AP not delivering client multicast to kernel')
            return
    record('test_multicast_rx', False, f'{LAB_IF} not found in /proc/net/dev')


# ── Test 5: UDP loopback — can we send AND receive multicast locally? ──────────
def test_udp_loopback():
    """Send a UDP multicast packet on wlp7s0 and verify the kernel delivers it locally."""
    MAGIC = b'localsend-test-' + str(int(time.time())).encode()
    received = threading.Event()

    def receiver():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            sock.bind(('', MCAST_PORT))
            mreq = struct.pack('4s4s',
                               socket.inet_aton(MCAST_GRP),
                               socket.inet_aton(LAB_GW))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            sock.settimeout(2.0)
            data, _ = sock.recvfrom(1024)
            if MAGIC in data:
                received.set()
        except Exception:
            pass
        finally:
            sock.close()

    t = threading.Thread(target=receiver, daemon=True)
    t.start()
    time.sleep(0.2)

    # Send the multicast packet out wlp7s0
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                          socket.inet_aton(LAB_GW))
        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        sender.sendto(MAGIC, (MCAST_GRP, MCAST_PORT))
    finally:
        sender.close()

    t.join(timeout=2.5)
    passed = received.is_set()
    record('test_udp_loopback', passed,
           'loopback multicast send→receive OK' if passed
           else 'sent multicast but did not receive it back on same host')


# ── Test 6: iptables not blocking UDP 53317 ───────────────────────────────────
def test_iptables_udp():
    out, _ = sh('iptables -S INPUT 2>/dev/null')
    drop_lines = [l for l in out.splitlines()
                  if ('DROP' in l or 'REJECT' in l)
                  and ('53317' in l or MCAST_GRP in l or '224.0.0' in l)]
    passed = not drop_lines
    record('test_iptables_udp', passed,
           'no DROP/REJECT rules for UDP 53317 or multicast' if passed
           else f'blocking rules found: {drop_lines}')


# ── Test 7: multicast packet visible on wlp7s0 via tcpdump ────────────────────
def test_wlp7s0_tx_multicast():
    """After sending a multicast, tcpdump should capture it on wlp7s0."""
    captured = threading.Event()
    proc = None

    def capture():
        nonlocal proc
        try:
            proc = subprocess.Popen(
                ['tcpdump', '-i', LAB_IF, '-n', '-c', '3',
                 f'udp and dst {MCAST_GRP} and dst port {MCAST_PORT}'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            out, _ = proc.communicate(timeout=4)
            if out.strip():
                captured.set()
        except Exception:
            pass

    t = threading.Thread(target=capture, daemon=True)
    t.start()
    time.sleep(0.3)

    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                          socket.inet_aton(LAB_GW))
        for _ in range(3):
            sender.sendto(b'test', (MCAST_GRP, MCAST_PORT))
            time.sleep(0.1)
    finally:
        sender.close()

    t.join(timeout=5)
    if proc and proc.poll() is None:
        proc.terminate()

    passed = captured.is_set()
    record('test_wlp7s0_tx_multicast', passed,
           f'tcpdump saw UDP {MCAST_GRP}:{MCAST_PORT} on {LAB_IF}' if passed
           else f'tcpdump saw NOTHING on {LAB_IF} — multicast not leaving the interface')


# ── Runner ─────────────────────────────────────────────────────────────────────
def run_all() -> list[dict]:
    if os.geteuid() != 0:
        print('WARNING: not running as root — iptables and tcpdump tests may fail')
    print(f'\n=== LocalSend Discovery TDD — {LAB_IF} / {MCAST_GRP}:{MCAST_PORT} ===\n')
    test_route_set()
    test_igmp_joined()
    test_localsend_udp()
    test_multicast_rx()
    test_udp_loopback()
    test_iptables_udp()
    test_wlp7s0_tx_multicast()
    passed = sum(1 for r in results if r['pass'])
    total = len(results)
    print(f'\n{passed}/{total} tests passed\n')
    return results


if __name__ == '__main__':
    run_all()
    sys.exit(0 if all(r['pass'] for r in results) else 1)
