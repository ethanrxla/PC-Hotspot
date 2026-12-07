---
name: pc-hotspot
description: Use when turning a Linux PC's spare WiFi card into a managed hotspot.
version: 1.0.0
author: ethanrxla
license: MIT
metadata:
  hermes:
    tags: [networking, wifi, hotspot, linux, tor, wireguard, homelab]
---

# PC-Hotspot: run a hotspot off a PC's WiFi card

Set up https://github.com/ethanrxla/PC-Hotspot on a Linux PC that has a WiFi card it
isn't using for internet. Devices join the PC's hotspot; the dashboard routes each one
Direct, through a WireGuard VPN, or through Tor, and logs DNS + TLS-SNI per device.

## When to Use
- User wants a hotspot/lab network from their PC's WiFi card (motherboard WiFi, USB adapter).
- User wants per-device VPN/Tor routing, a captive portal, or to see what devices on their
  own network connect to.
- Not for Windows/macOS hosts (needs Linux + NetworkManager), and only on networks the user owns.

## Requirements check (do this first, report results before installing)
1. Linux with NetworkManager: `nmcli general status`.
2. An **uplink that is not the WiFi card**: `ip route show default` (usually ethernet, or a
   second WiFi adapter). If the only WiFi card is also the internet connection, stop and say so:
   a single card can't be both (some cards support concurrent AP+client, but don't promise it).
3. The card supports AP mode: `iw list | sed -n '/Supported interface modes/,/:$/p'` must list `* AP`.
   Note the interface name from `iw dev` (e.g. `wlp7s0`).
4. `sudo` access. The dashboard runs as root because it edits iptables and `ip rule`.

## Install
```bash
git clone https://github.com/ethanrxla/PC-Hotspot.git && cd PC-Hotspot
sudo ./setup.sh
```
`setup.sh` is Debian/Ubuntu-family (`apt-get`): installs python3-flask, iw, iptables, tcpdump,
redsocks, dnsmasq-base, nmap, tor, wireguard-tools, pip installs `flask anthropic discord.py`,
copies `.env.example` to `.env`, **appends `torrc-append.conf` to `/etc/tor/torrc`, restarts tor,
and overwrites `/etc/redsocks.conf`**. Tell the user about the torrc/redsocks changes before
running it if they already use Tor or redsocks.

## Configure
1. Create the AP (the user picks the SSID and password; never invent or echo a password):
   `nmcli dev wifi hotspot ifname <wifi-if> ssid <name> password <pass>`.
   NetworkManager names the connection `Hotspot` and serves `10.42.0.0/24` via its own dnsmasq.
2. `.env`: leave `LAB_IF`/`WAN_IF` empty to auto-detect (first `type AP` interface in `iw dev`,
   default-route interface). If detection fails the code silently falls back to `wlp7s0`/`eth0`,
   so set them explicitly when names differ. `LAB_GW`/`LAB_SUBNET` default to NM's `10.42.0.1`
   and `10.42.0.0/24`; `NM_HOTSPOT` must match the connection name.
3. Optional (inert if unset): `DISCORD_WEBHOOK` (join/leave alerts), `DISCORD_BOT_TOKEN` +
   channel/guild ids (bot with `/ask /route /devices /kick`), `ANTHROPIC_API_KEY` (traffic analysis
   button). The user pastes keys into `.env` themselves.
4. VPN mode: copy `wg0.conf.template` to `wg0.conf` with the user's WireGuard config and keep
   `Table = off`, otherwise wg-quick replaces the host's default route and the PC loses its own
   internet path. The dashboard adds per-device policy routes (table 200) instead.

## Run and verify
- `./run.sh` starts the dashboard (`sudo python3 app.py`, port 9090) and the Discord bot together;
  Ctrl+C stops both. Run it in the background / a tmux pane if the agent session must continue.
- Verify:
  - `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:9090/` returns 200.
  - `curl -s http://127.0.0.1:9090/api/network/status` returns `"ap_up": true` and the connected count.
  - Join with a phone; it appears on `/devices` (DHCP leases + `iw dev <if> station dump`).
  - Per-device route check: `GET /api/route/diagnostics?ip=<device-ip>`; Tor check: `GET /api/route/tor-check`
    (`"ok": true` means Tor's SOCKS port answers as Tor).
  - LocalSend/multicast: `GET /api/network/test-discovery` (or `python3 test_discovery.py`).
- Routing modes per device: `normal` (NAT to uplink), `vpn` (WireGuard), `tor` (redsocks +
  Tor DNSPort, QUIC blocked to force TCP), `portal` (captive route chooser). LAN ranges bypass VPN/Tor.

## Safety
- Dashboard binds `0.0.0.0:9090` with no login. Keep it off untrusted networks; firewall 9090 on
  `WAN_IF` (e.g. `sudo iptables -I INPUT -i <wan-if> -p tcp --dport 9090 -j DROP`) and tell the user.
- The request log shows which domains each device visits (DNS + SNI, not contents). Only monitor
  devices on a network the user owns, and tell guests they're on a monitored network.
- `.env`, `wg0.conf`, `keys/`, `lab.db` are gitignored. Never commit or print them.

## Troubleshooting
- Hotspot won't start: `nmcli dev wifi hotspot` fails with "not supported" means no AP mode on that
  card/driver; a USB WiFi adapter whose driver supports AP mode is the fix (check with `iw list` before buying).
- Devices join but have no internet: `sysctl net.ipv4.ip_forward` must be 1 (NM's shared mode sets it),
  and `WAN_IF` must be the real uplink (`ip route show default`).
- Tor devices get no DNS: `systemctl status tor redsocks`, and confirm the torrc append is present.
