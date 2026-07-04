#!/usr/bin/env python3
"""
Lab Network Admin Bot — Claude-powered Discord bot
Slash commands for monitoring, scanning, and controlling the lab network.
"""
import discord
from discord import app_commands
from discord.ext import commands, tasks
import subprocess, re, os, sqlite3, time, json
from datetime import datetime, timezone
from ipaddress import ip_address


_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_env_file(path: str = os.path.join(_BASE_DIR, '.env')):
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                # Override if not set OR if sudo passed it as an empty string
                if not os.environ.get(key):
                    os.environ[key] = value
    except FileNotFoundError:
        pass


load_env_file()

try:
    import anthropic
except ImportError:
    anthropic = None

BOT_TOKEN     = os.environ.get('DISCORD_BOT_TOKEN', '')
ANTHROPIC_KEY = os.environ.get('ANTHROPIC_API_KEY', '')
WEBHOOK_URL   = os.environ.get('DISCORD_WEBHOOK', '')

LAB_IF  = os.environ.get('LAB_IF') or 'wlp7s0'
WAN_IF  = os.environ.get('WAN_IF') or 'enp8s0'
DB_PATH = os.environ.get('DB_PATH') or os.path.join(_BASE_DIR, 'lab.db')
LEASES  = os.environ.get('LEASES_FILE', '/var/lib/misc/dnsmasq.leases')
NM_LEASES = f'/var/lib/NetworkManager/dnsmasq-{LAB_IF}.leases'
DISCORD_CHANNEL_ID = os.environ.get('DISCORD_CHANNEL_ID', '')
DISCORD_CHANNEL_NAME = os.environ.get('DISCORD_CHANNEL_NAME', '')
DISCORD_GUILD_ID = os.environ.get('DISCORD_GUILD_ID', '')
DISCORD_GUILD_NAME = os.environ.get('DISCORD_GUILD_NAME', '')

try:
    claude = anthropic.Anthropic(api_key=ANTHROPIC_KEY) if anthropic and ANTHROPIC_KEY else None
except Exception as _e:
    print(f'[bot] Claude client init failed: {_e}')
    claude = None


def claude_unavailable_reason() -> str:
    if not anthropic:
        return 'The `anthropic` Python package is not installed. Run: `pip install anthropic`'
    if not ANTHROPIC_KEY:
        return (
            'ANTHROPIC_API_KEY is not set. '
            'Add it to `~/lab-dashboard/.env` as `ANTHROPIC_API_KEY=sk-ant-...` and restart `./run.sh`.'
        )
    return 'Claude client failed to initialize — check console logs and restart the bot.'

# ── system helpers ────────────────────────────────────────────────────────────

def sh(cmd: str) -> str:
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout.strip()


def lab_ip(ip: str) -> bool:
    try:
        parsed = ip_address(ip)
    except ValueError:
        return False
    return parsed.version == 4 and (parsed.is_private or str(parsed).startswith('10.42.0.'))


def parse_open_tcp_ports(raw: str) -> list[dict]:
    ports = []
    for line in raw.splitlines():
        m = re.match(r'^(\d+)/tcp\s+open\s+(\S+)(?:\s+(.*))?$', line.strip())
        if m:
            ports.append({
                'port': m.group(1),
                'service': m.group(2),
                'detail': (m.group(3) or '').strip(),
            })
    return ports


def get_stations() -> list:
    out = sh(f'iw dev {LAB_IF} station dump')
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
                (r'tx bitrate:\s+([\d.]+)',  'tx_mbps',   float),
            ]:
                m2 = re.search(pat, s)
                if m2:
                    cur[key] = cast(m2.group(1))
    if cur: result.append(cur)
    return result


def get_leases() -> dict:
    data = {}
    for lease_file in (NM_LEASES, LEASES):
        try:
            with open(lease_file) as f:
                for line in f:
                    p = line.strip().split()
                    if len(p) >= 4:
                        data[p[1].lower()] = {'ip': p[2], 'hostname': p[3] if p[3] != '*' else ''}
        except (FileNotFoundError, PermissionError):
            pass
    return data


def if_stats() -> dict:
    try:
        with open('/proc/net/dev') as f:
            for line in f:
                if LAB_IF + ':' in line:
                    p = line.split()
                    return {'rx': int(p[1]), 'tx': int(p[9])}
    except Exception:
        pass
    return {'rx': 0, 'tx': 0}


def parse_conf() -> dict:
    out = sh(
        "nmcli -t -f connection.id,802-11-wireless.ssid,802-11-wireless.band,"
        "802-11-wireless.channel,802-11-wireless-security.key-mgmt "
        "connection show Hotspot"
    )
    cfg = {}
    for line in out.splitlines():
        if ':' in line:
            k, v = line.split(':', 1)
            cfg[k] = v
    if cfg:
        band = cfg.get('802-11-wireless.band', '')
        return {
            'ssid': cfg.get('802-11-wireless.ssid', '?'),
            'channel': cfg.get('802-11-wireless.channel', '?'),
            'band': band,
            'hw_mode': 'a' if band == 'a' else 'g',
            'wpa_key_mgmt': cfg.get('802-11-wireless-security.key-mgmt', 'wpa-psk').upper(),
        }
    return {}


def ap_active() -> bool:
    out = sh("nmcli -t -f DEVICE,TYPE,STATE,CONNECTION dev")
    for line in out.splitlines():
        parts = line.split(':')
        if len(parts) >= 4 and parts[0] == LAB_IF and parts[2] == 'connected' and parts[3] == 'Hotspot':
            return True
    return False


def apply_routing(ip: str, mode: str):
    cleanup_cmds = [
        f'iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p tcp -j REDIRECT --to-ports 12345',
        f'iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p udp --dport 53 -j REDIRECT --to-ports 9053',
        f'iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p udp --dport 53 -j REDIRECT --to-ports 5353',  # legacy
        f'iptables -t nat -D PREROUTING -s {ip} -i {LAB_IF} -p tcp --dport 80 -j REDIRECT --to-ports 9090',
        f'iptables -t nat -D POSTROUTING -s {ip} -o wg0 -j MASQUERADE',
        f'iptables -D FORWARD -s {ip} -i {LAB_IF} -p udp --dport 443 -j REJECT',
        f'ip rule del from {ip} lookup 200',
    ]
    for cmd in cleanup_cmds:
        sh(f'while {cmd} 2>/dev/null; do :; done')

    if mode == 'tor':
        sh(f'iptables -t nat -I PREROUTING 1 -s {ip} -i {LAB_IF} -p udp --dport 53 -j REDIRECT --to-ports 9053')
        sh(f'iptables -t nat -I PREROUTING 1 -s {ip} -i {LAB_IF} -p tcp -j REDIRECT --to-ports 12345')
    elif mode == 'vpn':
        if not os.path.exists('/sys/class/net/wg0'):
            sh(f'wg-quick up {os.path.join(_BASE_DIR, "wg0.conf")} 2>/dev/null || wg-quick up wg0 2>/dev/null || true')
        sh('ip route replace default dev wg0 table 200 2>/dev/null || true')
        sh(f'iptables -t nat -A POSTROUTING -s {ip} -o wg0 -j MASQUERADE')
        sh(f'ip rule add from {ip} lookup 200 priority 100')
        sh('ip route flush cache 2>/dev/null || true')


def db_get_policy(mac: str) -> dict:
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        r = conn.execute('SELECT * FROM devices WHERE mac=?', (mac,)).fetchone()
        conn.close()
        return dict(r) if r else {}
    except Exception:
        return {}


def fmt(b: float) -> str:
    for u in ['B','KB','MB','GB']:
        if b < 1024: return f'{b:.1f} {u}'
        b /= 1024
    return f'{b:.1f} TB'


def dur(s: int) -> str:
    if s < 60:   return f'{s}s'
    if s < 3600: return f'{s//60}m {s%60}s'
    return f'{s//3600}h {(s%3600)//60}m'


def network_context() -> str:
    cfg   = parse_conf()
    devs  = get_stations()
    ls    = get_leases()
    stats = if_stats()
    ap, _ = subprocess.run('systemctl is-active hostapd', shell=True, capture_output=True, text=True), None
    lines = [
        "=== Lab Network State ===",
        f"SSID: {cfg.get('ssid','?')}  Channel: {cfg.get('channel','?')}  Band: {'5GHz' if cfg.get('hw_mode')=='a' else '2.4GHz'}",
        f"AP status: {'active' if ap_active() else 'down'}",
        f"Interfaces: lab={LAB_IF} wan={WAN_IF}",
        f"Total RX: {fmt(stats['rx'])}  TX: {fmt(stats['tx'])}",
        f"Connected devices: {len(devs)}",
    ]
    for d in devs:
        l   = ls.get(d['mac'], {})
        pol = db_get_policy(d['mac'])
        lines.append(
            f"  • {l.get('hostname',d['mac'])} | IP={l.get('ip','?')} MAC={d['mac']} "
            f"signal={d.get('signal','?')}dBm routing={pol.get('routing','normal')} "
            f"rx={fmt(d.get('rx_bytes',0))} tx={fmt(d.get('tx_bytes',0))}"
        )
    return '\n'.join(lines)


# ── bot setup ────────────────────────────────────────────────────────────────

intents = discord.Intents.default()
bot     = commands.Bot(command_prefix='!', intents=intents)
tree    = bot.tree

ROUTE_COLORS = {'normal': 0x3fb950, 'tor': 0x9333ea, 'vpn': 0x0ea5e9}


def db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


async def notification_channel():
    if DISCORD_CHANNEL_ID.isdigit():
        channel = bot.get_channel(int(DISCORD_CHANNEL_ID))
        if channel:
            return channel
        print(f'[bot] Configured DISCORD_CHANNEL_ID not found: {DISCORD_CHANNEL_ID}')
        return None

    guilds = bot.guilds
    if DISCORD_GUILD_ID.isdigit():
        guild = bot.get_guild(int(DISCORD_GUILD_ID))
        guilds = [guild] if guild else []
    elif DISCORD_GUILD_NAME:
        wanted_guild = DISCORD_GUILD_NAME.strip().lower()
        guilds = [g for g in bot.guilds if g.name.strip().lower() == wanted_guild]

    for guild in guilds:
        if DISCORD_CHANNEL_NAME:
            wanted = re.sub(r'[^a-z0-9]+', '-', DISCORD_CHANNEL_NAME.strip().lower()).strip('-')
            names = []
            for channel in guild.text_channels:
                channel_name = re.sub(r'[^a-z0-9]+', '-', channel.name.strip().lower()).strip('-')
                names.append(channel.name)
                if (
                    channel_name == wanted
                    or wanted in channel_name
                    or channel_name in wanted
                ) and channel.permissions_for(guild.me).send_messages:
                    return channel
            print(f'[bot] Configured channel "{DISCORD_CHANNEL_NAME}" not found in {guild.name}. Available: {", ".join(names)}')
            return None
        preferred = guild.system_channel
        if preferred and preferred.permissions_for(guild.me).send_messages:
            return preferred
        for channel in guild.text_channels:
            if channel.permissions_for(guild.me).send_messages:
                return channel
    return None


@tasks.loop(seconds=5)
async def notification_worker():
    channel = await notification_channel()
    if not channel:
        return

    try:
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT id, kind, payload FROM discord_notifications WHERE sent_at IS NULL ORDER BY id LIMIT 5"
            ).fetchall()
            for row in rows:
                payload = json.loads(row['payload'])
                if row['kind'] == 'new_device':
                    embed = discord.Embed(
                        title='📡 Device Joined Lab Network',
                        color=0x3fb950,
                        timestamp=datetime.now(timezone.utc),
                    )
                    embed.add_field(name='MAC Address', value=f"`{payload.get('mac','')}`", inline=True)
                    embed.add_field(name='IP Address', value=f"`{payload.get('ip','')}`", inline=True)
                    embed.add_field(name='Hostname', value=payload.get('hostname') or '—', inline=True)
                    embed.add_field(name='Vendor', value=payload.get('vendor') or '—', inline=True)
                    embed.add_field(name='OS', value=payload.get('os_guess') or 'Unknown', inline=False)
                    embed.set_footer(text='Lab Network Monitor')
                    await channel.send(embed=embed)
                elif row['kind'] == 'device_left':
                    embed = discord.Embed(
                        title='📴 Device Left Lab Network',
                        color=0xf85149,
                        timestamp=datetime.now(timezone.utc),
                    )
                    embed.add_field(name='MAC Address', value=f"`{payload.get('mac','')}`", inline=True)
                    embed.add_field(name='IP Address', value=f"`{payload.get('ip') or 'unknown'}`", inline=True)
                    embed.add_field(name='Hostname', value=payload.get('hostname') or '—', inline=True)
                    embed.set_footer(text='Lab Network Monitor')
                    await channel.send(embed=embed)
                conn.execute(
                    "UPDATE discord_notifications SET sent_at=? WHERE id=?",
                    (datetime.now().isoformat(), row['id']),
                )
    except Exception as e:
        print(f'[bot] notification worker error: {e}')


@bot.event
async def on_ready():
    await tree.sync()
    if not notification_worker.is_running():
        notification_worker.start()
    print(f'[bot] Online as {bot.user} (ID: {bot.user.id})')
    print('[bot] Guilds: ' + ', '.join(f'{g.name}({g.id})' for g in bot.guilds))
    channel = await notification_channel()
    print(f'[bot] Notification channel: {getattr(channel, "name", None)} ({getattr(channel, "id", None)})')
    print(f'[bot] Slash commands synced.')


# ── /status ───────────────────────────────────────────────────────────────────

@tree.command(name='status', description='Show AP and network status')
async def cmd_status(interaction: discord.Interaction):
    cfg   = parse_conf()
    devs  = get_stations()
    ls    = get_leases()
    stats = if_stats()
    ap_up = ap_active()

    embed = discord.Embed(
        title='📡 Lab Network',
        color=0x3fb950 if ap_up else 0xf85149,
        timestamp=datetime.now(timezone.utc)
    )
    embed.add_field(name='AP',      value='🟢 Running' if ap_up else '🔴 Down', inline=True)
    embed.add_field(name='SSID',    value=f'`{cfg.get("ssid","?")}`',           inline=True)
    embed.add_field(name='Channel', value=cfg.get('channel','?'),                inline=True)
    embed.add_field(name='Devices', value=str(len(devs)),                        inline=True)
    embed.add_field(name='RX',      value=fmt(stats['rx']),                      inline=True)
    embed.add_field(name='TX',      value=fmt(stats['tx']),                      inline=True)

    if devs:
        lines = []
        for d in devs:
            l = ls.get(d['mac'], {})
            sig = d.get('signal', -100)
            dot = '🟢' if sig > -65 else ('🟡' if sig > -80 else '🔴')
            lines.append(f"{dot} `{l.get('ip','?')}` — {l.get('hostname', d['mac'])}")
        embed.add_field(name='Online', value='\n'.join(lines), inline=False)

    await interaction.response.send_message(embed=embed)


# ── /devices ──────────────────────────────────────────────────────────────────

@tree.command(name='devices', description='List connected devices with details')
async def cmd_devices(interaction: discord.Interaction):
    devs = get_stations()
    ls   = get_leases()

    if not devs:
        await interaction.response.send_message('No devices connected.', ephemeral=True)
        return

    embed = discord.Embed(title=f'💻 Devices ({len(devs)} online)', color=0x58a6ff, timestamp=datetime.now(timezone.utc))
    for d in devs:
        l   = ls.get(d['mac'], {})
        pol = db_get_policy(d['mac'])
        sig = d.get('signal', -100)
        mode_icon = {'normal':'🌐','tor':'🧅','vpn':'🛡️'}.get(pol.get('routing','normal'),'🌐')
        embed.add_field(
            name=f"{mode_icon} {l.get('hostname','') or d['mac']}",
            value=(
                f"`{l.get('ip','?')}` · `{d['mac']}`\n"
                f"Signal: {'🟢' if sig>-65 else '🟡' if sig>-80 else '🔴'} {sig} dBm\n"
                f"↓ {fmt(d.get('rx_bytes',0))}  ↑ {fmt(d.get('tx_bytes',0))}\n"
                f"Online: {dur(d.get('conn_secs',0))}  Route: {pol.get('routing','normal')}"
            ),
            inline=True
        )
    await interaction.response.send_message(embed=embed)


# ── /scan ─────────────────────────────────────────────────────────────────────

@tree.command(name='scan', description='nmap scan a device — Claude summarizes results')
@app_commands.describe(ip='Target IP (e.g. 10.42.0.20)')
async def cmd_scan(interaction: discord.Interaction, ip: str):
    if not lab_ip(ip):
        await interaction.response.send_message('Invalid target. Use a private/lab IPv4 address.', ephemeral=True)
        return
    await interaction.response.defer()

    raw = sh(f'nmap -sV -O --osscan-guess -T4 --max-retries 2 {ip}')

    if claude:
        resp = claude.messages.create(
            model='claude-haiku-4-5-20251001',
            max_tokens=500,
            system='You are a network security analyst. Summarize nmap results concisely for a network admin. Use bullet points. Flag any risks.',
            messages=[{'role': 'user', 'content': f'Summarize this nmap scan:\n\n{raw}'}]
        )
        summary = resp.content[0].text
    else:
        summary = '_ANTHROPIC_API_KEY not set — raw output below_'

    embed = discord.Embed(title=f'🔍 Scan: {ip}', color=0xe3b341, timestamp=datetime.now(timezone.utc))
    if claude:
        embed.add_field(name='🤖 Claude Analysis', value=summary[:1020], inline=False)
    embed.add_field(name='Raw Output', value=f'```\n{raw[:900]}\n```', inline=False)
    await interaction.followup.send(embed=embed)


@tree.command(name='ports', description='Run a quick nmap open TCP port scan for a lab device')
@app_commands.describe(ip='Target private/lab IP, e.g. 10.42.0.64')
async def cmd_ports(interaction: discord.Interaction, ip: str):
    if not lab_ip(ip):
        await interaction.response.send_message('Invalid target. Use a private/lab IPv4 address.', ephemeral=True)
        return
    await interaction.response.defer()

    raw = sh(f'nmap -Pn --open -sS -T4 --max-retries 2 --host-timeout 45s {ip} 2>&1')
    if 'You requested a scan type which requires root privileges' in raw or 'QUITTING' in raw:
        raw = sh(f'nmap -Pn --open -sT -T4 --max-retries 2 --host-timeout 45s {ip} 2>&1')

    ports = parse_open_tcp_ports(raw)
    embed = discord.Embed(title=f'Open Ports: {ip}', color=0x58a6ff, timestamp=datetime.now(timezone.utc))
    if ports:
        lines = []
        for p in ports[:20]:
            detail = f" - {p['detail']}" if p['detail'] else ''
            lines.append(f"`{p['port']}/tcp` **{p['service']}**{detail}")
        embed.add_field(name='Open TCP Ports', value='\n'.join(lines), inline=False)
        if len(ports) > 20:
            embed.set_footer(text=f'Showing 20 of {len(ports)} open ports')
    else:
        embed.add_field(name='Open TCP Ports', value='No open TCP ports found, or host did not respond.', inline=False)
    embed.add_field(name='nmap Output', value=f'```\n{raw[:900]}\n```', inline=False)
    await interaction.followup.send(embed=embed)


# ── /route ────────────────────────────────────────────────────────────────────

@tree.command(name='route', description='Set routing mode for a device')
@app_commands.describe(ip='Device IP address')
@app_commands.choices(mode=[
    app_commands.Choice(name='🌐 Normal (direct NAT)',  value='normal'),
    app_commands.Choice(name='🧅 Tor (anonymous)',      value='tor'),
    app_commands.Choice(name='🛡️ VPN (WireGuard)',     value='vpn'),
])
async def cmd_route(interaction: discord.Interaction, ip: str, mode: app_commands.Choice[str]):
    if not lab_ip(ip):
        await interaction.response.send_message('Invalid target. Use a private/lab IPv4 address.', ephemeral=True)
        return
    apply_routing(ip, mode.value)
    embed = discord.Embed(
        title='🔀 Routing Updated',
        description=f'`{ip}` is now routed via **{mode.name}**',
        color=ROUTE_COLORS.get(mode.value, 0x58a6ff),
        timestamp=datetime.now(timezone.utc)
    )
    await interaction.response.send_message(embed=embed)


# ── /kick ─────────────────────────────────────────────────────────────────────

@tree.command(name='kick', description='Deauth and block a device from the network')
@app_commands.describe(mac='MAC address to kick (e.g. aa:bb:cc:dd:ee:ff)')
async def cmd_kick(interaction: discord.Interaction, mac: str):
    if not re.match(r'^([0-9a-f]{2}:){5}[0-9a-f]{2}$', mac.lower()):
        await interaction.response.send_message('Invalid MAC format.', ephemeral=True)
        return
    await interaction.response.defer()
    # Deauth via hostapd control interface
    sh(f'hostapd_cli deauthenticate {mac}')
    # Also block via iptables ebtables or MAC filter
    sh(f'iptables -I FORWARD -m mac --mac-source {mac} -j DROP')
    embed = discord.Embed(
        title='🚫 Device Kicked',
        description=f'`{mac}` deauthenticated and blocked.',
        color=0xf85149,
        timestamp=datetime.now(timezone.utc)
    )
    await interaction.followup.send(embed=embed)


# ── /ask ──────────────────────────────────────────────────────────────────────

@tree.command(name='ask', description='Ask Claude anything about your network')
@app_commands.describe(question='Your question or command')
async def cmd_ask(interaction: discord.Interaction, question: str):
    if not claude:
        await interaction.response.send_message(claude_unavailable_reason(), ephemeral=True)
        return
    await interaction.response.defer()

    ctx = network_context()
    resp = claude.messages.create(
        model='claude-sonnet-4-6',
        max_tokens=800,
        system=(
            'You are an expert network security assistant managing a home lab WiFi access point running on Linux. '
            'You have full visibility into the network. Be direct, technical, and actionable. '
            'When suggesting commands, format them in code blocks. '
            f'Current network state:\n\n{ctx}'
        ),
        messages=[{'role': 'user', 'content': question}]
    )
    answer = resp.content[0].text

    embed = discord.Embed(
        title=f'🤖 {question[:50]}{"…" if len(question)>50 else ""}',
        description=answer[:4000],
        color=0xcc785c,
        timestamp=datetime.now(timezone.utc)
    )
    embed.set_footer(text='Powered by Claude · Lab Network Admin')
    await interaction.followup.send(embed=embed)


# ── /help ─────────────────────────────────────────────────────────────────────

@tree.command(name='nethelp', description='Show all available bot commands')
async def cmd_help(interaction: discord.Interaction):
    embed = discord.Embed(title='📖 Lab Network Bot Commands', color=0x58a6ff)
    cmds = [
        ('/status',       'AP status, device count, throughput'),
        ('/devices',      'All connected devices with details'),
        ('/ports <ip>',   'Quick nmap open TCP port scan'),
        ('/scan <ip>',    'nmap scan + Claude security analysis'),
        ('/route <ip>',   'Set device routing: Normal / Tor / VPN'),
        ('/kick <mac>',   'Deauth and block a device'),
        ('/ask <q>',      'Ask Claude anything about your network'),
        ('/nethelp',      'This menu'),
    ]
    for name, desc in cmds:
        embed.add_field(name=f'`{name}`', value=desc, inline=False)
    embed.set_footer(text='Powered by Claude Sonnet · lab-net')
    await interaction.response.send_message(embed=embed)


@tree.command(name='notifytest', description='Send a test notification to the configured bot channel')
async def cmd_notifytest(interaction: discord.Interaction):
    channel = await notification_channel()
    if not channel:
        await interaction.response.send_message('No writable notification channel found.', ephemeral=True)
        return
    embed = discord.Embed(
        title='Lab Network Test',
        description=f'Notifications are going to #{channel.name}.',
        color=0x58a6ff,
        timestamp=datetime.now(timezone.utc),
    )
    await channel.send(embed=embed)
    await interaction.response.send_message(f'Sent test notification to #{channel.name}.', ephemeral=True)


if __name__ == '__main__':
    if not BOT_TOKEN or BOT_TOKEN == 'PASTE_REAL_BOT_TOKEN_HERE':
        print('[bot] ERROR: Set DISCORD_BOT_TOKEN in .env first.')
        print('[bot] Get it from: discord.com/developers → your app → Bot tab → Reset Token')
        exit(1)
    bot.run(BOT_TOKEN)
