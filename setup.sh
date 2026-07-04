#!/usr/bin/env bash
# Lab dashboard one-time setup. Run with sudo.
set -e
cd "$(dirname "$0")"

echo "[+] Installing system packages..."
apt-get update
apt-get install -y python3 python3-pip python3-flask iw iproute2 iptables \
                   tcpdump redsocks dnsmasq-base nmap tor wireguard-tools

echo "[+] Installing Python packages..."
pip3 install --break-system-packages flask anthropic discord.py 2>/dev/null \
    || pip3 install flask anthropic discord.py

if [ ! -f .env ]; then
    cp .env.example .env
    echo "[+] Created .env from template."
fi

if [ -f torrc-append.conf ] && ! grep -q 'Lab network transparent proxy' /etc/tor/torrc 2>/dev/null; then
    cat torrc-append.conf >> /etc/tor/torrc
    systemctl restart tor
    echo "[+] Tor transparent-proxy config appended and Tor restarted."
fi

if [ -f redsocks.conf ]; then
    cp redsocks.conf /etc/redsocks.conf
    systemctl enable --now redsocks
    echo "[+] redsocks configured."
fi

echo
echo "Done. Next steps:"
echo "  1. Edit .env — set LAB_IF/WAN_IF (or leave empty for auto-detect) and any API keys."
echo "  2. Create your hotspot: nmcli dev wifi hotspot ifname <wifi-if> ssid <name> password <pass>"
echo "  3. (Optional VPN mode) put a WireGuard config at ./wg0.conf with Table=off."
echo "  4. Start the dashboard: ./run.sh"
