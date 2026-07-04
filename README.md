# PC-Hotspot — Lab Network Dashboard

*Run a hotspot off of your PC's motherboard's WiFi card.*

Turn a spare WiFi card on a Linux PC into a fully managed lab hotspot: per-device
routing policies (Direct / VPN / Tor), a branded captive portal, live traffic and
request monitoring with TLS-SNI domain labeling, a Claude-powered traffic analyst,
and a Discord bot — all driven from a self-hosted web dashboard.

## Screenshots

| Overview | Connected devices |
|----------|-------------------|
| ![Overview](docs/overview.png) | ![Devices](docs/devices.png) |
| AP status, throughput totals, and connected stations | Per-device routing (Normal / VPN / Tor) with live signal & data usage |

| Live traffic | Requests + SNI |
|--------------|----------------|
| ![Traffic](docs/traffic.png) | ![Requests](docs/requests.png) |
| Real-time RX/TX throughput and per-device totals | Live DNS + HTTPS log with per-connection domains and one-click Claude analysis |

| Claude traffic analysis | Captive portal |
|-------------------------|----------------|
| ![Claude analysis](docs/claude-analysis.png) | ![Captive portal](docs/captive-portal.png) |
| Claude summarizes destinations, flags anomalies, and recommends actions | Branded route chooser new devices see on first join |

| Routing settings | Network settings | Discord bot |
|------------------|------------------|-------------|
| ![Routing settings](docs/routing-settings.png) | ![Network settings](docs/network-settings.png) | ![Discord bot](docs/discord-bot.png) |
| Default policy for new devices | Edit SSID / passphrase / channel | Join alerts + slash commands |

## Features

- **WiFi hotspot management** — control a NetworkManager AP (SSID, passphrase, channel) from the browser
- **Per-device routing policies**, applied automatically on connect and persisted across restarts:
  - `normal` — plain NAT to your uplink
  - `tor` — transparent Tor routing (redsocks + Tor SOCKS/DNSPort), with RFC 1918 bypass so LAN tools keep working
  - `vpn` — WireGuard policy routing (e.g. ProtonVPN) via `ip rule` + table 200, also with LAN bypass
  - `portal` — captive portal that redirects HTTP to a branded route chooser
- **Request monitor with TLS-SNI domain labeling** — parses the TLS ClientHello so HTTPS
  connections show the real domain (e.g. `youtube.com`) instead of a bare IP, alongside DNS queries
- **Claude traffic analysis** — one click summarizes top destinations, flags suspicious
  endpoints (WHOIS/ASN-worthy IPs), and recommends actions
- **LocalSend-friendly networking** — multicast route, `multicast_to_unicast`,
  firewall ACCEPTs on UDP 53317, and active HTTP registration so devices
  discover each other even where WiFi AP multicast is unreliable
- **Device monitor + Discord bot** — detects joins/leaves via DHCP leases + station dump,
  posts alerts, and exposes `/ask`, `/route`, `/devices`, `/kick` slash commands
- **Diagnostics** — per-device routing state plus a TDD multicast test suite
  (`test_discovery.py`, also at `GET /api/network/test-discovery`)

## Requirements

- Linux with NetworkManager, a WiFi card that supports AP mode, and a wired/second uplink
- Python 3.10+, Flask
- `iw`, `iptables`, `iproute2`, `tcpdump`, `redsocks`, `tor`, `wireguard-tools` (for the respective modes)

## Setup

```bash
git clone https://github.com/ethanrxla/PC-Hotspot.git && cd PC-Hotspot
sudo ./setup.sh          # installs packages, creates .env, configures tor/redsocks
nano .env                # set LAB_IF/WAN_IF (or leave blank to auto-detect), keys
nmcli dev wifi hotspot ifname <wifi-if> ssid MyLab password <password>
./run.sh                 # starts dashboard on http://<gateway-ip>:9090
```

For VPN mode, drop a WireGuard config at `./wg0.conf` (see `wg0.conf.template`).
Use `Table = off` so wg-quick doesn't hijack the host default route — the
dashboard adds policy routes per device instead.

## How routing modes work

- **Tor**: iptables PREROUTING redirects the device's TCP to redsocks (→ Tor SOCKS5)
  and DNS to Tor's DNSPort. RFC 1918 destinations get RETURN rules above the
  catch-all so the LAN stays reachable. UDP 443 (QUIC) is rejected to force TCP.
- **VPN**: `ip rule from <ip> lookup 200` sends the device's traffic to a table whose
  default route is `wg0`, with priority-99 rules exempting private ranges.
- **Portal**: subnet-wide HTTP redirect to the dashboard, with per-IP RETURN
  exemptions for approved devices.

## Configuration

All settings read from `.env` (see `.env.example`). `LAB_IF` / `WAN_IF` auto-detect
the AP interface and default-route uplink when left blank. Optional integrations
(`DISCORD_WEBHOOK`, `DISCORD_BOT_TOKEN`, `ANTHROPIC_API_KEY`) are inert if unset.

## Security notes

- The dashboard runs as root (it manages iptables/ip rules) and binds `0.0.0.0:9090` —
  keep it on a trusted LAN or firewall it off the WAN side.
- `.env`, `wg0.conf`, `keys/`, and `lab.db` are gitignored; never commit credentials.
- HTTPS request contents stay end-to-end encrypted; the monitor only sees DNS
  lookups, TCP connection targets, and the plaintext TLS SNI hostname.
