#!/usr/bin/env python3
from flask import Flask, render_template, request, jsonify, redirect, url_for, flash
import subprocess, re, os, sqlite3, time, threading, json, socket
from datetime import datetime, timezone
from collections import deque
try:
    import urllib.request as urllib_req
except ImportError:
    urllib_req = None

# ── env loading ────────────────────────────────────────────────────────────────
def load_env_file(path: str = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')):
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, val = line.split('=', 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if not os.environ.get(key):
                    os.environ[key] = val
    except FileNotFoundError:
        pass

load_env_file()

app = Flask(__name__)
app.secret_key = os.urandom(32)

def _sh(cmd: str):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    return r.stdout.strip(), r.returncode


def _detect_lab_if():
    """Find the WiFi interface currently in AP (hotspot) mode."""
    out, _ = _sh('iw dev 2>/dev/null')
    iface = None
    for line in out.splitlines():
        m = re.match(r'\s*Interface\s+(\S+)', line)
        if m:
            iface = m.group(1)
        elif 'type AP' in line and iface:
            return iface
    return None


def _detect_wan_if():
    """Find the default-route (internet uplink) interface."""
    out, _ = _sh("ip route show default 2>/dev/null | awk '/default/{print $5; exit}'")
    return out or None


HOSTAPD_CONF  = os.environ.get('HOSTAPD_CONF', '/etc/hostapd/hostapd.conf')
NM_HOTSPOT    = os.environ.get('NM_HOTSPOT', 'Hotspot')
LAB_IF        = os.environ.get('LAB_IF') or _detect_lab_if() or 'wlp7s0'
WAN_IF        = os.environ.get('WAN_IF') or _detect_wan_if() or 'eth0'
LAB_GW        = os.environ.get('LAB_GW', '10.42.0.1')
LAB_SUBNET    = os.environ.get('LAB_SUBNET', '10.42.0.0/24')
LEASES_FILE   = os.environ.get('LEASES_FILE', '/var/lib/misc/dnsmasq.leases')
NM_LEASES_FILE = f'/var/lib/NetworkManager/dnsmasq-{LAB_IF}.leases'
DB_PATH       = os.environ.get('DB_PATH') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lab.db')

# ── Discord webhook — paste your URL here ────────────────────────────────────
DISCORD_WEBHOOK = os.environ.get('DISCORD_WEBHOOK', '')
# ── Claude AI ─────────────────────────────────────────────────────────────────
try:
    import anthropic as _anthropic_mod
    _claude_key = os.environ.get('ANTHROPIC_API_KEY', '')
    claude_client = _anthropic_mod.Anthropic(api_key=_claude_key) if _claude_key else None
except Exception as _e:
    print(f'[app] Claude init failed: {_e}')
    _anthropic_mod = None
    claude_client = None

_traffic_history = deque(maxlen=60)
_last_stats: dict = {}
_active_lease_macs: set[str] = set()
_active_station_macs: set[str] = set()
_notified_connected_macs: set[str] = set()


# ── system helpers ────────────────────────────────────────────────────────────

def run(cmd: str):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    return r.stdout.strip(), r.returncode


def run_args(args: list[str], sensitive: bool = False, warn: bool = True):
    r = subprocess.run(args, capture_output=True, text=True)
    out = r.stdout.strip()
    err = r.stderr.strip()
    if r.returncode != 0 and warn:
        label = args[:]
        if sensitive:
            label = [label[0], label[1], '...']
        print(f'[cmd] failed {label}: {err or out}')
    return out, r.returncode


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS devices (
            mac        TEXT PRIMARY KEY,
            alias      TEXT DEFAULT "",
            routing    TEXT DEFAULT "normal",
            first_seen TEXT,
            last_seen  TEXT
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS known_macs (
            mac TEXT PRIMARY KEY,
            notified_at TEXT
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS discord_notifications (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            kind       TEXT NOT NULL,
            payload    TEXT NOT NULL,
            created_at TEXT NOT NULL,
            sent_at    TEXT
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS traffic_samples (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_ms    INTEGER NOT NULL,
            rx_bps   REAL NOT NULL,
            tx_bps   REAL NOT NULL,
            total_rx INTEGER NOT NULL,
            total_tx INTEGER NOT NULL
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS request_events (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            event_key TEXT NOT NULL UNIQUE,
            ts        TEXT NOT NULL,
            kind      TEXT NOT NULL,
            src       TEXT NOT NULL,
            dst       TEXT NOT NULL,
            detail    TEXT,
            raw       TEXT,
            seen_at   TEXT NOT NULL
        )''')
        c.execute("DELETE FROM devices WHERE mac GLOB '[0-9]*.[0-9]*.[0-9]*.[0-9]*'")
        # Default: show captive portal on new device connect
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('default_routing','portal')")


def get_setting(key: str, default: str = '') -> str:
    try:
        with db() as c:
            r = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            return r['value'] if r else default
    except Exception:
        return default


def set_setting(key: str, value: str):
    with db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, value))


def parse_conf() -> dict:
    cfg = {}
    try:
        with open(HOSTAPD_CONF) as f:
            for line in f:
                s = line.strip()
                if s and '=' in s and not s.startswith('#'):
                    k, v = s.split('=', 1)
                    cfg[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return cfg


def write_conf(updates: dict):
    lines = []
    remaining = dict(updates)
    try:
        with open(HOSTAPD_CONF) as f:
            for line in f:
                s = line.strip()
                if s and '=' in s and not s.startswith('#'):
                    k = s.split('=', 1)[0].strip()
                    if k in remaining:
                        lines.append(f'{k}={remaining.pop(k)}\n')
                        continue
                lines.append(line)
    except FileNotFoundError:
        pass
    with open(HOSTAPD_CONF, 'w') as f:
        f.writelines(lines)


def _nmcli_kv(args: list[str], sensitive: bool = False) -> dict:
    out, code = run_args(args, sensitive=sensitive)
    if code != 0:
        return {}
    data = {}
    for line in out.splitlines():
        if ':' in line:
            key, value = line.split(':', 1)
            data[key.strip()] = value.strip()
    return data


def hotspot_password() -> str:
    out, code = run_args(
        ['nmcli', '-s', '-g', '802-11-wireless-security.psk', 'connection', 'show', NM_HOTSPOT],
        sensitive=True,
    )
    return out if code == 0 else ''


def hotspot_cfg() -> dict:
    """Return the live AP config. NetworkManager is the active AP backend."""
    nm = _nmcli_kv([
        'nmcli', '-t',
        '-f', 'connection.id,802-11-wireless.ssid,802-11-wireless.band,802-11-wireless.channel,802-11-wireless-security.key-mgmt,ipv4.method',
        'connection', 'show', NM_HOTSPOT,
    ])
    if not nm:
        return parse_conf()

    band = nm.get('802-11-wireless.band', '')
    channel = nm.get('802-11-wireless.channel', '')
    key_mgmt = nm.get('802-11-wireless-security.key-mgmt', 'wpa-psk')
    return {
        'backend': 'NetworkManager',
        'connection': nm.get('connection.id', NM_HOTSPOT),
        'interface': LAB_IF,
        'ssid': nm.get('802-11-wireless.ssid', ''),
        'wpa_passphrase': hotspot_password(),
        'channel': channel,
        'band': band,
        'hw_mode': 'a' if band == 'a' else 'g',
        'wpa_key_mgmt': key_mgmt.upper() if key_mgmt else 'WPA-PSK',
        'country_code': 'US',
        'ieee80211ax': '0',
        'ipv4_method': nm.get('ipv4.method', ''),
    }


def hotspot_active() -> bool:
    out, code = run_args(['nmcli', '-t', '-f', 'DEVICE,TYPE,STATE,CONNECTION', 'dev'])
    if code != 0:
        return False
    for line in out.splitlines():
        parts = line.split(':')
        if len(parts) >= 4 and parts[0] == LAB_IF and parts[2] == 'connected' and parts[3] == NM_HOTSPOT:
            return True
    return False


def hotspot_update(ssid: str, passphrase: str, channel: str):
    band = 'a' if channel in {'36', '40', '44', '48', '149', '153', '157', '161'} else 'bg'
    args = [
        'nmcli', 'connection', 'modify', NM_HOTSPOT,
        '802-11-wireless.ssid', ssid,
        '802-11-wireless.band', band,
        '802-11-wireless.channel', channel,
        '802-11-wireless-security.key-mgmt', 'wpa-psk',
        'connection.autoconnect', 'yes',
        'ipv4.method', 'shared',
    ]
    if passphrase:
        args.extend(['802-11-wireless-security.psk', passphrase])

    _, code = run_args(args, sensitive=bool(passphrase))
    if code != 0:
        return False, 'Failed to save the NetworkManager hotspot profile.'

    # hostapd is the old backend for this dashboard. Keep it stopped so it does
    # not race the NetworkManager hotspot if it was left in auto-restart.
    run('systemctl stop hostapd 2>/dev/null || true')

    _, code = run_args(['nmcli', 'connection', 'up', NM_HOTSPOT])
    if code != 0:
        return False, 'Saved settings, but NetworkManager could not restart the hotspot.'
    return True, ''


def hotspot_restart():
    run('systemctl stop hostapd 2>/dev/null || true')
    _, code = run_args(['nmcli', 'connection', 'up', NM_HOTSPOT])
    return code == 0


def stations() -> list:
    out, _ = run(f'iw dev {LAB_IF} station dump')
    result, cur = [], {}
    for line in out.splitlines():
        m = re.match(r'Station\s+([0-9a-f:]{17})', line.strip())
        if m:
            if cur: result.append(cur)
            cur = {'mac': m.group(1)}
        elif cur:
            s = line.strip()
            for pat, key, cast in [
                (r'signal:\s+([-\d]+)',     'signal',    int),
                (r'rx bytes:\s+(\d+)',       'rx_bytes',  int),
                (r'tx bytes:\s+(\d+)',       'tx_bytes',  int),
                (r'connected time:\s+(\d+)', 'conn_secs', int),
                (r'rx bitrate:\s+([\d.]+)',  'rx_mbps',   float),
                (r'tx bitrate:\s+([\d.]+)',  'tx_mbps',   float),
            ]:
                m2 = re.search(pat, s)
                if m2:
                    cur[key] = cast(m2.group(1))
    if cur: result.append(cur)
    return result


def leases() -> dict:
    data = {}
    for lease_file in (NM_LEASES_FILE, LEASES_FILE):
        try:
            with open(lease_file) as f:
                for line in f:
                    parts = line.strip().split()
                    if len(parts) >= 4:
                        _, mac, ip, host = parts[0], parts[1], parts[2], parts[3]
                        data[mac.lower()] = {'ip': ip, 'hostname': host if host != '*' else ''}
        except (FileNotFoundError, PermissionError):
            pass
    return data


def if_stats(iface: str) -> dict:
    try:
        with open('/proc/net/dev') as f:
            for line in f:
                if iface + ':' in line:
                    p = line.split()
                    return {'rx': int(p[1]), 'tx': int(p[9])}
    except Exception:
        pass
    return {'rx': 0, 'tx': 0}


def sample():
    global _last_stats
    now = time.time()
    s = if_stats(LAB_IF)
    if _last_stats:
        dt = now - _last_stats['ts']
        if dt > 0:
            sample_row = {
                'ts': int(now * 1000),
                'rx': max(0, (s['rx'] - _last_stats['rx']) / dt),
                'tx': max(0, (s['tx'] - _last_stats['tx']) / dt),
            }
            _traffic_history.append(sample_row)
            try:
                with db() as c:
                    c.execute(
                        'INSERT INTO traffic_samples(ts_ms,rx_bps,tx_bps,total_rx,total_tx) VALUES(?,?,?,?,?)',
                        (sample_row['ts'], sample_row['rx'], sample_row['tx'], s['rx'], s['tx'])
                    )
                    c.execute(
                        'DELETE FROM traffic_samples WHERE id NOT IN '
                        '(SELECT id FROM traffic_samples ORDER BY id DESC LIMIT 7200)'
                    )
            except Exception as e:
                print(f'[traffic] persist failed: {e}')
    _last_stats = {'ts': now, **s}


def traffic_history(limit: int = 120) -> list:
    try:
        with db() as c:
            rows = c.execute(
                'SELECT ts_ms,rx_bps,tx_bps FROM traffic_samples ORDER BY id DESC LIMIT ?',
                (limit,)
            ).fetchall()
        return [
            {'ts': r['ts_ms'], 'rx': r['rx_bps'], 'tx': r['tx_bps']}
            for r in reversed(rows)
        ]
    except Exception:
        return list(_traffic_history)[-limit:]


_RFC1918 = ['127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16']


def apply_routing(ip: str, mode: str):
    # Clear all existing rules for this IP. Delete in loops because iptables
    # can contain duplicate rules from earlier dashboard runs.
    cleanup_cmds = [
        f'iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p tcp -j REDIRECT --to-ports 12345',
        f'iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p udp --dport 53 -j REDIRECT --to-ports 9053',
        f'iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p udp --dport 53 -j REDIRECT --to-ports 5353',  # legacy
        f'iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p tcp --dport 80 -j REDIRECT --to-ports 9090',
        f'iptables -t nat -D POSTROUTING -s {ip} -o wg0 -j MASQUERADE',
        f'iptables -D FORWARD -s {ip} -i {LAB_IF} -p udp --dport 443 -j REJECT',
        f'ip rule del from {ip} lookup 200',
        # Cleanup RFC 1918 bypass rules (Tor: iptables RETURN; VPN: ip rule to main)
        *[f'iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -d {cidr} -j RETURN'
          for cidr in _RFC1918],
        *[f'ip rule del from {ip} to {cidr} lookup main priority 99'
          for cidr in _RFC1918],
    ]
    for cmd in cleanup_cmds:
        _, rc = run(f'while {cmd} 2>/dev/null; do :; done')

    if mode == 'tor':
        # Insert order matters: each -I PREROUTING 1 pushes prior rules DOWN.
        # We want the final chain order to be:
        #   1. RETURN for RFC1918 (LAN bypasses Tor — exit nodes can't reach private IPs)
        #   2. REDIRECT DNS → Tor DNSPort
        #   3. REDIRECT TCP → redsocks
        # So insert Tor rules FIRST (they end up at bottom), RFC1918 LAST (end up at top).
        cmds_tor = [
            f'iptables -I FORWARD 1 -s {ip} -i {LAB_IF} -p udp --dport 443 -j REJECT',
            f'iptables -t nat -I PREROUTING 1 -s {ip} -i {LAB_IF} -p tcp -j REDIRECT --to-ports 12345',
            f'iptables -t nat -I PREROUTING 1 -s {ip} -i {LAB_IF} -p udp --dport 53 -j REDIRECT --to-ports 9053',
        ]
        for cmd in cmds_tor:
            _, rc = run(cmd)
            if rc != 0:
                print(f'[routing] WARN: tor rule failed (rc={rc}): {cmd}')
        # RFC 1918 bypass inserted LAST so they land above the Tor catch-all.
        # Tor exit nodes can't reach private IPs; this keeps LAN tools working.
        for cidr in reversed(_RFC1918):
            _, rc = run(f'iptables -t nat -I PREROUTING 1 -s {ip} -i {LAB_IF} -d {cidr} -j RETURN')
            if rc != 0:
                print(f'[routing] WARN: RFC1918 RETURN failed for {cidr}')

    elif mode == 'vpn':
        # Bring up ProtonVPN/WireGuard on demand. wg0.conf uses Table=off so
        # wg-quick does not hijack the host default route.
        if not os.path.exists('/sys/class/net/wg0'):
            _wg_conf = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'wg0.conf')
            run(f'wg-quick up {_wg_conf} 2>/dev/null || wg-quick up wg0 2>/dev/null || true')
        if not os.path.exists('/sys/class/net/wg0'):
            print(f'[routing] vpn requested for {ip}, but wg0 is not up')
            return
        # RFC 1918 bypass: higher-priority ip rules that send local traffic via
        # the main table instead of wg0. Priority 99 beats the VPN rule at 100.
        # Without this, LAN tools (LocalSend, dashboard) break on VPN mode.
        for cidr in _RFC1918:
            run(f'ip rule add from {ip} to {cidr} lookup main priority 99 2>/dev/null || true')
        # Policy route: all non-local traffic from this IP uses table 200 (default = wg0)
        run('ip route replace default dev wg0 table 200 2>/dev/null || true')
        run(f'iptables -t nat -A POSTROUTING -s {ip} -o wg0 -j MASQUERADE')
        run(f'ip rule add from {ip} lookup 200 priority 100')
        run('ip route flush cache 2>/dev/null || true')


def mac_for_ip(ip: str) -> str:
    for mac, info in leases().items():
        if info.get('ip') == ip:
            return mac
    return ''


_HEXLINE = re.compile(r'\s+0x[0-9a-f]+:\s+([0-9a-f ]+)')


def _hexline_bytes(line: str) -> bytes:
    """Turn a tcpdump `-x` hex-dump line into raw bytes (empty if not a hex line)."""
    m = _HEXLINE.match(line)
    if not m:
        return b''
    try:
        return bytes.fromhex(m.group(1).replace(' ', ''))
    except ValueError:
        return b''


def _extract_sni(pkt: bytes) -> str:
    """Extract the TLS Server Name Indication (domain) from a raw IPv4/TCP packet.

    HTTPS encrypts the HTTP layer, so the URL/Host is unreadable — but the TLS
    ClientHello names the server in plaintext (SNI extension). Parsing it lets an
    HTTPS row show e.g. 'youtube.com' instead of a bare IP. Returns '' when the
    packet is not a ClientHello or uses Encrypted Client Hello.
    """
    try:
        if len(pkt) < 40 or (pkt[0] >> 4) != 4 or pkt[9] != 6:
            return ''                                   # not IPv4 / not TCP
        ihl = (pkt[0] & 0x0f) * 4
        tcp_off = ((pkt[ihl + 12] >> 4) & 0x0f) * 4
        p = pkt[ihl + tcp_off:]                          # TCP payload = TLS record
        if len(p) < 43 or p[0] != 0x16 or p[5] != 0x01:  # handshake + client_hello
            return ''
        i = 5 + 4 + 2 + 32                               # rec hdr + hs hdr + version + random
        if i >= len(p):
            return ''
        i += 1 + p[i]                                    # session id
        if i + 2 > len(p):
            return ''
        i += 2 + int.from_bytes(p[i:i + 2], 'big')       # cipher suites
        if i + 1 > len(p):
            return ''
        i += 1 + p[i]                                    # compression methods
        if i + 2 > len(p):
            return ''
        ext_end = min(len(p), i + 2 + int.from_bytes(p[i:i + 2], 'big'))
        i += 2
        while i + 4 <= ext_end:
            etype = int.from_bytes(p[i:i + 2], 'big')
            elen = int.from_bytes(p[i + 2:i + 4], 'big')
            i += 4
            if etype == 0x0000:                          # server_name
                if i + 5 > len(p):
                    return ''
                nlen = int.from_bytes(p[i + 3:i + 5], 'big')
                name = p[i + 5:i + 5 + nlen]
                try:
                    host = name.decode('ascii')
                except UnicodeDecodeError:
                    return ''
                return host if re.match(r'^[A-Za-z0-9.\-]+$', host) else ''
            i += elen
        return ''
    except Exception:
        return ''


def request_events() -> list:
    # -x adds a hex dump per packet so we can parse the TLS SNI (domain) for HTTPS.
    cmd = [
        'timeout', '2',
        'tcpdump', '-p', '-l', '-nn', '-tt', '-x', '-i', LAB_IF, '-c', '80',
        '(udp port 53 or tcp port 53 or tcp port 80 or tcp port 443)',
    ]
    # timeout sends SIGTERM to tcpdump after 2s — tcpdump exits non-zero when killed,
    # which is expected; suppress the false failure warning.
    out, _ = run_args(cmd, warn=False)
    events = []
    cur = None            # event for the packet whose hex we're accumulating
    pkt = bytearray()

    def finalize():
        if cur is None:
            return
        if cur['type'] == 'https':
            sni = _extract_sni(bytes(pkt))
            if sni:
                cur['detail'] = sni
        if cur['src'].startswith('10.42.0.'):
            events.append(cur)

    for line in out.splitlines():
        if ' IP ' in line:
            finalize()                                   # close the previous packet
            cur, pkt = None, bytearray()
            ts = line.split()[0]
            event = {'ts': ts, 'raw': line, 'type': 'connection', 'src': '', 'dst': '', 'detail': ''}
            dns = re.search(r'IP ([\d.]+)\.\d+ > ([\d.]+)\.53:.*\? ([^ ]+)', line)
            if dns:
                event.update({'type': 'dns', 'src': dns.group(1), 'dst': dns.group(2), 'detail': dns.group(3).rstrip('.')})
                cur = event
            else:
                conn = re.search(r'IP ([\d.]+)\.\d+ > ([\d.]+)\.(80|443):', line)
                if conn:
                    port = conn.group(3)
                    event.update({
                        'type': 'https' if port == '443' else 'http',
                        'src': conn.group(1),
                        'dst': conn.group(2),
                        'detail': f'tcp/{port}',
                    })
                    cur = event
        else:
            hb = _hexline_bytes(line)
            if hb:
                pkt.extend(hb)
    finalize()                                           # close the last packet
    if events:
        now = datetime.now().isoformat()
        try:
            with db() as c:
                for ev in events:
                    event_key = f"{ev['ts']}|{ev['type']}|{ev['src']}|{ev['dst']}|{ev['detail']}"
                    c.execute(
                        '''INSERT OR IGNORE INTO request_events
                           (event_key,ts,kind,src,dst,detail,raw,seen_at)
                           VALUES(?,?,?,?,?,?,?,?)''',
                        (event_key, ev['ts'], ev['type'], ev['src'], ev['dst'], ev.get('detail', ''), ev.get('raw', ''), now)
                    )
                c.execute(
                    'DELETE FROM request_events WHERE id NOT IN '
                    '(SELECT id FROM request_events ORDER BY id DESC LIMIT 5000)'
                )
        except Exception as e:
            print(f'[requests] persist failed: {e}')
    try:
        with db() as c:
            rows = c.execute(
                'SELECT ts,kind,src,dst,detail,raw FROM request_events ORDER BY id DESC LIMIT 200'
            ).fetchall()
        return [
            {
                'ts': r['ts'],
                'type': r['kind'],
                'src': r['src'],
                'dst': r['dst'],
                'detail': r['detail'] or '',
                'raw': r['raw'] or '',
            }
            for r in rows
        ]
    except Exception:
        return events[-50:]


def route_diagnostics(ip: str = '') -> dict:
    checks = {}
    for name, cmd in {
        'public_ip_direct': 'curl -s --max-time 8 https://api.ipify.org',
        'tor_check': 'curl -s --max-time 15 --socks5-hostname 127.0.0.1:9050 https://check.torproject.org/api/ip',
        'wg_show': 'wg show 2>&1',
        'ip_rule': 'ip rule show',
        'vpn_table': 'ip route show table 200 2>&1',
        'nat_rules': 'iptables -t nat -S 2>&1',
        'forward_rules': 'iptables -S FORWARD 2>&1',
        'listeners': "ss -ltnup | grep -E '(:9050|:9053|:12345|:53|:9090)' || true",
    }.items():
        out, code = run(cmd)
        checks[name] = {'ok': code == 0, 'output': out[-5000:]}
    if ip:
        checks['client_ip'] = {'ok': True, 'output': ip}
        with db() as c:
            rows = [dict(r) for r in c.execute('SELECT * FROM devices WHERE mac=? OR mac=?', (mac_for_ip(ip), ip))]
        checks['client_route_rows'] = {'ok': True, 'output': json.dumps(rows, default=str)}
    return checks


def fmt_bytes(b):
    b = float(b)
    for u in ['B', 'KB', 'MB', 'GB']:
        if b < 1024: return f'{b:.1f} {u}'
        b /= 1024
    return f'{b:.1f} TB'


def fmt_dur(s):
    s = int(s)
    if s < 60:   return f'{s}s'
    if s < 3600: return f'{s//60}m {s%60}s'
    return f'{s//3600}h {(s%3600)//60}m'


app.jinja_env.filters['fmt_bytes'] = fmt_bytes
app.jinja_env.filters['fmt_dur']   = fmt_dur


# ── Discord bot ───────────────────────────────────────────────────────────────

def detect_os(ip: str) -> str:
    """Run nmap OS detection. Returns best guess or 'Unknown'."""
    out, code = run(f'nmap -O --osscan-guess -T4 --max-retries 2 {ip} 2>/dev/null')
    if code != 0:
        return 'Unknown'
    # Try aggressive guess first
    for pattern in [
        r'Aggressive OS guesses?:\s*(.+?)(?:\n|$)',
        r'OS details?:\s*(.+?)(?:\n|$)',
        r'Running:\s*(.+?)(?:\n|$)',
    ]:
        m = re.search(pattern, out)
        if m:
            return m.group(1).strip()[:80]
    return 'Unknown'


def mac_vendor(mac: str) -> str:
    """Look up MAC vendor from OUI prefix."""
    oui = mac.replace(':', '').upper()[:6]
    oui_file = '/usr/share/nmap/nmap-mac-prefixes'
    if os.path.exists(oui_file):
        out, _ = run(f'grep -i "^{oui}" {oui_file} 2>/dev/null | head -1')
        if out:
            parts = out.split(None, 1)
            return parts[1] if len(parts) > 1 else 'Unknown'
    return 'Unknown'


def discord_notify(mac: str, ip: str, hostname: str, os_guess: str, vendor: str):
    payload = {
        "kind": "new_device",
        "mac": mac,
        "ip": ip,
        "hostname": hostname,
        "os_guess": os_guess,
        "vendor": vendor,
        "created_at": datetime.now().isoformat(),
    }
    try:
        with db() as c:
            c.execute(
                "INSERT INTO discord_notifications(kind,payload,created_at) VALUES(?,?,?)",
                ("new_device", json.dumps(payload), payload["created_at"]),
            )
    except Exception as e:
        print(f'[discord] queue failed: {e}')

    if not DISCORD_WEBHOOK:
        return
    color = 0x3fb950  # green
    webhook_payload = {
        "embeds": [{
            "title": "📡 New Device on Lab Network",
            "color": color,
            "fields": [
                {"name": "MAC Address", "value": f"`{mac}`",      "inline": True},
                {"name": "IP Address",  "value": f"`{ip}`",       "inline": True},
                {"name": "Hostname",    "value": hostname or "—",  "inline": True},
                {"name": "Vendor",      "value": vendor or "—",    "inline": True},
                {"name": "OS (nmap)",   "value": os_guess or "—",  "inline": False},
            ],
            "footer": {"text": "Lab Network Monitor"},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }]
    }
    try:
        data = json.dumps(webhook_payload).encode()
        req = urllib_req.Request(
            DISCORD_WEBHOOK,
            data=data,
            headers={'Content-Type': 'application/json'},
            method='POST'
        )
        urllib_req.urlopen(req, timeout=10)
    except Exception as e:
        print(f'[discord] webhook failed, queued for bot delivery: {e}')


def discord_leave_notify(mac: str, ip: str = '', hostname: str = ''):
    created_at = datetime.now().isoformat()
    payload = {
        "kind": "device_left",
        "mac": mac,
        "ip": ip,
        "hostname": hostname,
        "created_at": created_at,
    }
    try:
        with db() as c:
            c.execute(
                "INSERT INTO discord_notifications(kind,payload,created_at) VALUES(?,?,?)",
                ("device_left", json.dumps(payload), created_at),
            )
        print(f'[monitor] Device left: {mac} {ip} {hostname}')
    except Exception as e:
        print(f'[discord] leave queue failed: {e}')


def _monitor_loop():
    """Background thread: watch leases file for new devices, notify Discord."""
    global _active_lease_macs, _active_station_macs, _notified_connected_macs
    print('[monitor] Device monitor started.')
    last_mtime = 0
    tick = 0
    while True:
        try:
            # Periodic LocalSend push (every ~30s): re-register the gateway's identity
            # with each reachable lab client so clients keep finding the gateway even
            # after a LocalSend restart, without relying on flaky WiFi multicast.
            if tick % 30 == 0:
                for ip in _lab_client_ips():
                    threading.Thread(target=_localsend_register,
                                     args=(ip,), daemon=True).start()
            tick += 1
            mtime = 0
            for lease_file in (NM_LEASES_FILE, LEASES_FILE):
                try:
                    mtime = max(mtime, os.path.getmtime(lease_file))
                except (FileNotFoundError, PermissionError):
                    pass
            devs = stations()
            station_macs = {d['mac'].lower() for d in devs}
            if mtime != last_mtime or station_macs != _active_station_macs:
                last_mtime = mtime
                ls = leases()
                lease_macs = set(ls)
                with db() as c:
                    known = {r['mac'] for r in c.execute('SELECT mac FROM known_macs')}
                    connected_with_leases = station_macs & lease_macs if station_macs else lease_macs
                    for mac in sorted(connected_with_leases):
                        if mac not in _notified_connected_macs:
                            info = ls.get(mac, {})
                            ip       = info.get('ip', '')
                            hostname = info.get('hostname', '')
                            print(f'[monitor] New device: {mac} {ip} {hostname}')
                            # OS detection in a sub-thread so we don't block
                            threading.Thread(
                                target=_notify_new_device,
                                args=(mac, ip, hostname),
                                daemon=True
                            ).start()
                            c.execute('INSERT OR IGNORE INTO known_macs(mac, notified_at) VALUES(?,?)',
                                      (mac, datetime.now().isoformat()))
                            _notified_connected_macs.add(mac)
                    for mac in sorted(_active_station_macs - station_macs):
                        info = ls.get(mac, {})
                        discord_leave_notify(mac, info.get('ip', ''), info.get('hostname', ''))
                        _notified_connected_macs.discard(mac)
                    _active_lease_macs = lease_macs
                    _active_station_macs = station_macs
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f'[monitor] error: {e}')
        time.sleep(1)


def portal_default_setup():
    """Subnet-wide catch-all: redirect any non-exempted lab device's HTTP to the portal.

    This fires immediately when the AP is active, before any device connects,
    so there is no race between 'device connects' and 'iptables rule applied'.
    Per-IP RETURN rules inserted by portal_redirect_off() exempt authenticated devices.
    """
    run(f'while iptables -t nat -D PREROUTING -s {LAB_SUBNET} -i {LAB_IF} -p tcp --dport 80 -j REDIRECT --to-ports 9090 2>/dev/null; do :; done')
    run(f'iptables -t nat -A PREROUTING -s {LAB_SUBNET} -i {LAB_IF} -p tcp --dport 80 -j REDIRECT --to-ports 9090')
    # Route LocalSend discovery multicast (224.0.0.167) out the lab interface so
    # "Search Devices" packets reach clients on wlp7s0.
    run(f'ip route replace 224.0.0.167/32 dev {LAB_IF} 2>/dev/null || true')
    # Fix B: Tell the WiFi driver to convert multicast → per-client unicast.
    # In AP mode multicast frames are otherwise not reliably delivered to stations.
    run(f'iw dev {LAB_IF} set multicast_to_unicast on 2>/dev/null || true')
    run(f'echo 1 > /proc/sys/net/ipv4/conf/{LAB_IF}/mc_forwarding 2>/dev/null || true')
    # Fix C: Ensure iptables INPUT allows UDP 53317 from lab clients (multicast + unicast).
    run(f'iptables -C INPUT -i {LAB_IF} -p udp --dport 53317 -j ACCEPT 2>/dev/null || '
        f'iptables -I INPUT 1 -i {LAB_IF} -p udp --dport 53317 -j ACCEPT')
    run(f'iptables -C INPUT -i {LAB_IF} -p udp --sport 53317 -j ACCEPT 2>/dev/null || '
        f'iptables -I INPUT 1 -i {LAB_IF} -p udp --sport 53317 -j ACCEPT')
    # Client isolation (AP isolate) silently drops client→AP multicast/broadcast.
    out, _ = run(f'iw dev {LAB_IF} info 2>/dev/null')
    if 'client isolation' in out.lower():
        print(f'[portal] WARNING: client isolation on {LAB_IF} may block client multicast')
    # Bridge multicast snooping drops multicast for groups it hasn't seen IGMP joins for.
    run('for b in /sys/devices/virtual/net/*/bridge/multicast_snooping; do '
        '[ -f "$b" ] && echo 0 > "$b" 2>/dev/null || true; done')
    print(f'[portal] LocalSend multicast → {LAB_IF} (multicast_to_unicast enabled)')
    print(f'[portal] Subnet catch-all active: {LAB_SUBNET} → port 9090')


def portal_redirect_on(ip: str):
    """Put this device back on the captive portal (remove RETURN exemption)."""
    apply_routing(ip, 'normal')
    # Remove per-IP RETURN exemption → device falls through to subnet catch-all
    run(f'while iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p tcp --dport 80 -j RETURN 2>/dev/null; do :; done')
    # Also clean up any legacy per-IP REDIRECT rules from before this refactor
    run(f'while iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p tcp --dport 80 -j REDIRECT --to-ports 9090 2>/dev/null; do :; done')


def portal_redirect_off(ip: str):
    """Exempt this IP from the subnet portal redirect (insert a RETURN rule before the catch-all)."""
    run(f'while iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p tcp --dport 80 -j RETURN 2>/dev/null; do :; done')
    run(f'while iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p tcp --dport 80 -j REDIRECT --to-ports 9090 2>/dev/null; do :; done')
    run(f'iptables -t nat -I PREROUTING 1 -s {ip} -i {LAB_IF} -p tcp --dport 80 -j RETURN')


LOCALSEND_PORT = 53317


def _localsend_own_info():
    """Fetch this gateway's own LocalSend device info + the scheme it serves on.

    Returns (info_dict, scheme) or (None, None) if LocalSend isn't running here.
    LocalSend serves HTTPS with a self-signed cert by default, HTTP if configured.
    """
    if urllib_req is None:
        return None, None
    import ssl
    ctx = ssl._create_unverified_context()
    for scheme in ('https', 'http'):
        try:
            with urllib_req.urlopen(
                    f'{scheme}://127.0.0.1:{LOCALSEND_PORT}/api/localsend/v2/info',
                    timeout=2, context=ctx if scheme == 'https' else None) as r:
                info = json.loads(r.read())
                info.setdefault('port', LOCALSEND_PORT)
                info.setdefault('protocol', scheme)
                return info, scheme
        except Exception:
            pass
    return None, None


def _lab_client_ips():
    """Current lab-client IPs from the ARP/neighbour table on the lab interface.

    More reliable than the DHCP lease file (which can be empty or unreadable) for
    knowing which devices are actually reachable right now.
    """
    prefix = LAB_GW.rsplit('.', 1)[0] + '.'   # e.g. '10.42.0.'
    out, _ = run(f'ip neigh show dev {LAB_IF} 2>/dev/null')
    ips = []
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0].startswith(prefix) \
                and any(s in line for s in ('REACHABLE', 'STALE', 'DELAY', 'PROBE')):
            ips.append(parts[0])
    return ips


_localsend_state: dict = {}   # client_ip -> bool (last register succeeded)


def _localsend_register(client_ip: str) -> bool:
    """Register this gateway with a lab client over HTTP so they discover each other.

    LocalSend's own discovery uses UDP multicast (224.0.0.167:53317), which this
    WiFi card does not carry reliably in AP mode (wlp7s0 multicast_rx stays 0). The
    v2 `/register` endpoint is a multicast-free handshake: POSTing our info to a
    client makes the client list the gateway AND prompts it to register back, so the
    gateway's own "Search Devices" list picks up the client — as long as LocalSend
    is running on both ends. Returns True if the client accepted the register.

    Logs only on state change to avoid spamming the 30s sweep. For a device whose
    LocalSend is often closed, LocalSend Favorites (add it by IP) is a persistent
    alternative that survives restarts.
    """
    if urllib_req is None:
        return False
    my_info, _ = _localsend_own_info()
    if my_info is None:
        return False  # LocalSend not running on the gateway
    import ssl
    ctx = ssl._create_unverified_context()
    payload = json.dumps(my_info).encode()
    ok = False
    for scheme in ('https', 'http'):
        req = urllib_req.Request(
            f'{scheme}://{client_ip}:{LOCALSEND_PORT}/api/localsend/v2/register',
            data=payload, method='POST',
            headers={'Content-Type': 'application/json'})
        try:
            urllib_req.urlopen(req, timeout=3,
                               context=ctx if scheme == 'https' else None)
            ok = True
            break
        except Exception:
            pass
    if ok != _localsend_state.get(client_ip):
        print(f'[localsend] {client_ip} ' +
              ('discoverable (register handshake ok)' if ok
               else 'unreachable (its LocalSend is closed)'))
        _localsend_state[client_ip] = ok
    return ok


def _notify_new_device(mac: str, ip: str, hostname: str):
    with db() as c:
        existing = c.execute('SELECT routing FROM devices WHERE mac=?', (mac,)).fetchone()
    if existing:
        mode = existing['routing'] or 'normal'
        if mode == 'portal':
            portal_redirect_on(ip)
            print(f'[monitor] Captive portal active for saved device {ip}')
        else:
            portal_redirect_off(ip)
            apply_routing(ip, mode)
            print(f'[monitor] Re-applied saved routing={mode} for {ip}')
    else:
        default = get_setting('default_routing', 'portal')
        if default == 'portal':
            # Show captive portal only for devices without a saved policy.
            portal_redirect_on(ip)
            print(f'[monitor] Captive portal active for {ip}')
        else:
            apply_routing(ip, default)
            print(f'[monitor] Auto-applied routing={default} for {ip}')
    threading.Thread(target=_localsend_register, args=(ip,), daemon=True).start()

    vendor   = mac_vendor(mac)
    os_guess = detect_os(ip)
    print(f'[monitor] Notifying Discord: {mac} {ip} vendor={vendor} os={os_guess}')
    discord_notify(mac, ip, hostname, os_guess, vendor)


# ── routes ────────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    sample()
    cfg      = hotspot_cfg()
    devs     = stations()
    ls       = leases()
    stats    = if_stats(LAB_IF)
    return render_template('index.html',
        cfg=cfg, devs=devs, leases=ls,
        stats=stats, ap_up=hotspot_active())


@app.route('/devices')
def devices_page():
    devs = stations()
    ls   = leases()
    now  = datetime.now().isoformat()
    default_policy = get_setting('default_routing', 'portal')
    with db() as c:
        for d in devs:
            c.execute('''INSERT INTO devices(mac,routing,first_seen,last_seen) VALUES(?,?,?,?)
                ON CONFLICT(mac) DO UPDATE SET last_seen=excluded.last_seen''',
                (d['mac'], default_policy, now, now))
        policies = {r['mac']: dict(r) for r in c.execute('SELECT * FROM devices')}
    result = []
    for d in devs:
        mac = d['mac']
        l   = ls.get(mac, {})
        pol = policies.get(mac, {})
        result.append({**d,
            'ip':       l.get('ip', '—'),
            'hostname': l.get('hostname', ''),
            'alias':    pol.get('alias', ''),
            'routing':  pol.get('routing', 'normal'),
        })
    return render_template('devices.html', devices=result)


@app.route('/devices/<mac>/update', methods=['POST'])
def update_device(mac):
    routing = request.form.get('routing', 'normal')
    if routing not in {'portal', 'normal', 'tor', 'vpn'}:
        routing = 'normal'
    alias   = request.form.get('alias', '')
    now     = datetime.now().isoformat()
    with db() as c:
        c.execute('''INSERT INTO devices(mac,alias,routing,first_seen,last_seen) VALUES(?,?,?,?,?)
            ON CONFLICT(mac) DO UPDATE SET alias=excluded.alias, routing=excluded.routing, last_seen=excluded.last_seen''',
            (mac, alias, routing, now, now))
    ip = leases().get(mac, {}).get('ip')
    if ip:
        if routing == 'portal':
            portal_redirect_on(ip)
        else:
            portal_redirect_off(ip)
            apply_routing(ip, routing)
    flash(f'Device {mac} → {routing}.', 'success')
    return redirect(url_for('devices_page'))


@app.route('/network', methods=['GET', 'POST'])
def network():
    if request.method == 'POST':
        ssid   = request.form.get('ssid', '').strip()
        passwd = request.form.get('passphrase', '').strip()
        ch     = request.form.get('channel', '6').strip()
        if not ssid:
            flash('SSID cannot be empty.', 'error')
        elif passwd and len(passwd) < 8:
            flash('Passphrase must be at least 8 characters.', 'error')
        else:
            ok, err = hotspot_update(ssid, passwd, ch)
            if ok:
                flash(f'Network updated — broadcasting "{ssid}" on channel {ch}.', 'success')
                return redirect(url_for('network'))
            flash(err, 'error')
    return render_template('network.html', cfg=hotspot_cfg(), ap_up=hotspot_active())


@app.route('/api/network/status')
def api_network_status():
    cfg = hotspot_cfg()
    devs = stations()
    return jsonify({
        'ap_up': hotspot_active(),
        'cfg': {k: v for k, v in cfg.items() if k != 'wpa_passphrase'},
        'connected_devices': len(devs),
        'totals': if_stats(LAB_IF),
        'checked_at': datetime.now().isoformat(timespec='seconds'),
    })


@app.route('/traffic')
def traffic_page():
    return render_template('traffic.html')


@app.route('/requests')
def requests_page():
    return render_template('requests.html')


@app.route('/api/traffic')
def api_traffic():
    sample()
    devs = stations()
    ls   = leases()
    with db() as c:
        policies = {r['mac']: dict(r) for r in c.execute('SELECT * FROM devices')}
    return jsonify({
        'history': traffic_history(120),
        'devices': [{
            'mac':      d['mac'],
            'ip':       ls.get(d['mac'], {}).get('ip', ''),
            'hostname': ls.get(d['mac'], {}).get('hostname', d['mac']),
            'routing':  policies.get(d['mac'], {}).get('routing', 'normal'),
            'rx':       d.get('rx_bytes', 0),
            'tx':       d.get('tx_bytes', 0),
            'signal':   d.get('signal', 0),
        } for d in devs],
        'totals': if_stats(LAB_IF),
    })


@app.route('/api/requests')
def api_requests():
    events = request_events()
    ls = leases()
    ip_hosts = {info['ip']: info.get('hostname', '') for info in ls.values()
                if info.get('ip') and info.get('hostname')}
    for ev in events:
        ev['hostname'] = ip_hosts.get(ev['src'], '')
    return jsonify({'events': events, 'ip_hosts': ip_hosts})


@app.route('/api/route/diagnostics')
def api_route_diagnostics():
    ip = request.args.get('ip', '')
    return jsonify(route_diagnostics(ip))


@app.route('/api/route/tor-check')
def api_route_tor_check():
    out, code = run('curl -s --max-time 15 --socks5-hostname 127.0.0.1:9050 https://check.torproject.org/api/ip')
    ok = code == 0 and '"IsTor":true' in out
    return jsonify({'ok': ok, 'output': out})


@app.route('/api/route/test', methods=['POST'])
def api_route_test():
    ip = request.form.get('ip', '').strip()
    mode = request.form.get('mode', 'normal').strip()
    if not re.match(r'^[\d.]+$', ip) or mode not in {'normal', 'tor', 'vpn'}:
        return jsonify({'ok': False, 'error': 'invalid ip or mode'}), 400
    apply_routing(ip, mode)
    mac = mac_for_ip(ip) or ip
    now = datetime.now().isoformat()
    with db() as c:
        c.execute('''INSERT INTO devices(mac,alias,routing,first_seen,last_seen) VALUES(?,?,?,?,?)
            ON CONFLICT(mac) DO UPDATE SET routing=excluded.routing, last_seen=excluded.last_seen''',
            (mac, '', mode, now, now))
    return jsonify({'ok': True, 'mode': mode, 'diagnostics': route_diagnostics(ip)})


@app.route('/api/ap/restart', methods=['POST'])
def restart_ap():
    ok = hotspot_restart()
    return jsonify({'ok': ok})


@app.route('/api/network/setup', methods=['POST'])
def api_network_setup():
    portal_default_setup()
    return jsonify({'ok': True, 'multicast_route': f'224.0.0.167 → {LAB_IF}'})


@app.route('/api/network/test-discovery')
def api_test_discovery():
    import test_discovery as td
    td.results.clear()
    td.run_all()
    passed = sum(1 for r in td.results if r['pass'])
    return jsonify({'ok': passed == len(td.results), 'passed': passed,
                    'total': len(td.results), 'tests': td.results})


@app.route('/api/redsocks/restart', methods=['POST'])
def api_redsocks_restart():
    redsocks_apply()
    _, rc = run('systemctl is-active redsocks')
    return jsonify({'ok': rc == 0, 'status': 'active' if rc == 0 else 'inactive'})


@app.route('/api/webhook', methods=['GET', 'POST'])
def set_webhook():
    global DISCORD_WEBHOOK
    if request.method == 'POST':
        url = (request.json or {}).get('url', '').strip()
        if url and not re.match(r'^https://discord\.com/api/webhooks/\d+/[\w-]+$', url):
            return jsonify({'ok': False, 'error': 'Invalid Discord webhook URL'}), 400
        DISCORD_WEBHOOK = url
        return jsonify({'ok': True})
    return jsonify({'configured': bool(DISCORD_WEBHOOK)})


@app.route('/api/requests/analyze', methods=['POST'])
def api_requests_analyze():
    if not claude_client:
        reason = ('ANTHROPIC_API_KEY not configured — add it to .env and restart'
                  if not os.environ.get('ANTHROPIC_API_KEY')
                  else 'anthropic package not installed — run: pip install anthropic')
        return jsonify({'ok': False, 'error': reason}), 503
    try:
        with db() as c:
            rows = c.execute(
                'SELECT ts,kind,src,dst,detail FROM request_events ORDER BY id DESC LIMIT 300'
            ).fetchall()
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    if not rows:
        return jsonify({'ok': False, 'error': 'No request events to analyze yet'}), 400

    ls = leases()
    ip_host = {info['ip']: info.get('hostname', '') for info in ls.values() if info.get('ip')}
    def h(ip): return ip_host.get(ip, '') or ip

    from collections import Counter
    dns_q   = Counter()
    https_t = Counter()
    http_t  = Counter()
    clients = Counter()
    for r in rows:
        clients[h(r['src'])] += 1
        if r['kind'] == 'dns':
            dns_q[r['detail']] += 1
        elif r['kind'] == 'https':
            https_t[r['dst']] += 1
        elif r['kind'] == 'http':
            http_t[r['dst']] += 1

    cfg = hotspot_cfg()
    summary = (
        f"Lab network — {len(rows)} recent events, {len(clients)} active clients\n"
        f"SSID: {cfg.get('ssid','?')}  Devices connected: {len(stations())}\n\n"
        f"Top DNS queries: {', '.join(f'{d}({c}x)' for d,c in dns_q.most_common(20))}\n\n"
        f"Top HTTPS destinations (IPs): {', '.join(f'{d}({c}x)' for d,c in https_t.most_common(15))}\n\n"
        f"Top HTTP destinations (IPs): {', '.join(f'{d}({c}x)' for d,c in http_t.most_common(10))}\n\n"
        f"Clients by traffic volume: {', '.join(f'{c}({n}x)' for c,n in clients.most_common())}"
    )
    try:
        resp = claude_client.messages.create(
            model='claude-haiku-4-5-20251001',
            max_tokens=900,
            system=(
                'You are a network security analyst reviewing home lab WiFi traffic. '
                'Analyze patterns and identify: heavy data users, unusual destinations, '
                'potential security concerns, suspicious behavior, and notable observations. '
                'Be concise, direct, and actionable. Use bullet points. '
                'Flag security issues prominently with ⚠️.'
            ),
            messages=[{'role': 'user', 'content': f'Analyze this lab network traffic summary:\n\n{summary}'}],
        )
        return jsonify({'ok': True, 'analysis': resp.content[0].text})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/block', methods=['POST'])
def api_block():
    from ipaddress import ip_address as _ip
    data = request.json or {}
    target = data.get('target', '').strip()
    try:
        _ip(target)
    except ValueError:
        return jsonify({'ok': False, 'error': 'invalid IP address'}), 400
    run(f'iptables -I FORWARD -d {target} -j DROP')
    run(f'iptables -I FORWARD -s {target} -j DROP')
    print(f'[block] Blocked {target}')
    return jsonify({'ok': True, 'target': target})


@app.route('/api/unblock', methods=['POST'])
def api_unblock():
    from ipaddress import ip_address as _ip
    data = request.json or {}
    target = data.get('target', '').strip()
    try:
        _ip(target)
    except ValueError:
        return jsonify({'ok': False, 'error': 'invalid IP address'}), 400
    run(f'iptables -D FORWARD -d {target} -j DROP 2>/dev/null || true')
    run(f'iptables -D FORWARD -s {target} -j DROP 2>/dev/null || true')
    print(f'[block] Unblocked {target}')
    return jsonify({'ok': True, 'target': target})


# ── Captive portal ────────────────────────────────────────────────────────────

@app.route('/portal')
def portal():
    """Captive portal: device picks their routing mode."""
    # Get client IP — works for directly connected clients
    ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    return render_template('portal.html', ip=ip)


@app.route('/hotspot-detect.html')
@app.route('/library/test/success.html')
@app.route('/generate_204')
@app.route('/gen_204')
@app.route('/ncsi.txt')
@app.route('/connecttest.txt')
@app.route('/redirect')
def captive_probe():
    """Return the portal for OS captive-network checks."""
    ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    return render_template('portal.html', ip=ip), 200


@app.route('/portal/choose', methods=['POST'])
def portal_choose():
    from ipaddress import ip_address as _ip, AddressValueError
    ip   = request.form.get('ip', '').strip()
    mode = request.form.get('mode', 'normal')
    if mode not in {'normal', 'tor', 'vpn'}:
        mode = 'normal'
    try:
        _ip(ip)
        valid_ip = True
    except (ValueError, AddressValueError):
        valid_ip = False
    if ip and valid_ip:
        portal_redirect_off(ip)
        apply_routing(ip, mode)
        # Save to DB
        now = datetime.now().isoformat()
        mac = mac_for_ip(ip) or ip
        with db() as c:
            c.execute('''INSERT INTO devices(mac,alias,routing,first_seen,last_seen) VALUES(?,?,?,?,?)
                ON CONFLICT(mac) DO UPDATE SET routing=excluded.routing, last_seen=excluded.last_seen''',
                (mac, '', mode, now, now))
    return render_template('portal_done.html', mode=mode)


# ── Settings ──────────────────────────────────────────────────────────────────

@app.route('/settings', methods=['GET', 'POST'])
def settings():
    if request.method == 'POST':
        default_routing = request.form.get('default_routing', 'portal')
        set_setting('default_routing', default_routing)
        flash(f'Default routing set to "{default_routing}".', 'success')
        return redirect(url_for('settings'))
    return render_template('settings.html',
        default_routing=get_setting('default_routing', 'portal'))


def redsocks_apply():
    conf_src = os.path.join(os.path.dirname(__file__), 'redsocks.conf')
    if os.path.exists(conf_src):
        run(f'cp {conf_src} /etc/redsocks.conf')
        run('systemctl restart redsocks 2>/dev/null || true')
        print('[startup] redsocks config applied and restarted')


if __name__ == '__main__':
    init_db()
    sample()
    redsocks_apply()
    portal_default_setup()
    # Restore saved routings for devices that were already known
    try:
        ls = leases()
        ip_by_mac = {mac: info.get('ip', '') for mac, info in ls.items()}
        with db() as c:
            known = c.execute("SELECT mac, routing FROM devices WHERE routing != 'portal'").fetchall()
        for row in known:
            ip = ip_by_mac.get(row['mac'], '')
            if ip:
                portal_redirect_off(ip)
                apply_routing(ip, row['routing'])
                print(f'[startup] Restored routing={row["routing"]} for {ip}')
                threading.Thread(target=_localsend_register, args=(ip,), daemon=True).start()
    except Exception as e:
        print(f'[startup] routing restore failed: {e}')
    t = threading.Thread(target=_monitor_loop, daemon=True)
    t.start()
    app.run(host='0.0.0.0', port=9090, debug=False)
