#!/usr/bin/env bash
# One-time setup for Tor transparent proxy + WireGuard
# Run: sudo bash ~/lab-dashboard/setup-tor-wg.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"

LAB_IF=wlp7s0
WAN_IF=enp8s0

echo "=== Configuring Tor ==="
# Append our settings if not already present
if ! grep -q "DNSPort" /etc/tor/torrc; then
    cat "$DIR/torrc-append.conf" >> /etc/tor/torrc
    echo "[+] Tor config updated."
else
    echo "[=] Tor already configured."
fi
systemctl restart tor@default 2>/dev/null || systemctl restart tor
sleep 2
if systemctl is-active --quiet tor@default 2>/dev/null || systemctl is-active --quiet tor; then
    echo "[+] Tor is running."
else
    echo "[!] Tor failed to start — check: journalctl -u tor"
fi

echo ""
echo "=== Configuring redsocks ==="
cp "$DIR/redsocks.conf" /etc/redsocks.conf
systemctl restart redsocks
sleep 1
if ss -tlnp | grep -q 12345; then
    echo "[+] redsocks listening on :12345 → Tor :9050"
else
    echo "[!] redsocks not listening — check: journalctl -u redsocks"
fi

echo ""
echo "=== Configuring WireGuard ==="
if grep -q "PASTE_PEER_PUBLIC_KEY_HERE" "$DIR/wg0.conf"; then
    echo "[!] wg0.conf peer not filled in yet — skipping wg-quick up."
    echo "    Edit ~/lab-dashboard/wg0.conf, then run: sudo wg-quick up /home/$(logname)/lab-dashboard/wg0.conf"
    echo "    Or use a VPN provider config (Mullvad/ProtonVPN export wg configs directly)."
else
    cp "$DIR/wg0.conf" /etc/wireguard/wg0.conf
    chmod 600 /etc/wireguard/wg0.conf
    wg-quick up wg0 2>/dev/null || true
    systemctl enable wg-quick@wg0
    echo "[+] WireGuard wg0 up."
fi

echo ""
echo "=== WireGuard VPN routing table ==="
# Policy routing: table 200 routes all traffic through wg0
# Per-device rules are added by the dashboard when routing=vpn
ip route flush table 200 2>/dev/null || true
if ip link show wg0 &>/dev/null; then
    ip route add default dev wg0 table 200
    echo "[+] VPN route table 200 ready."
else
    echo "[=] wg0 not up yet — run this after WireGuard is configured:"
    echo "    sudo ip route add default dev wg0 table 200"
fi

echo ""
echo "=== Verifying Tor connectivity ==="
TOR_IP=$(curl -s --socks5 127.0.0.1:9050 https://check.torproject.org/api/ip 2>/dev/null | grep -o '"IP":"[^"]*"' | cut -d'"' -f4)
if [ -n "$TOR_IP" ]; then
    echo "[+] Tor is working. Exit IP: $TOR_IP"
else
    echo "[=] Tor check skipped (no curl/connectivity). Test manually:"
    echo "    curl --socks5 127.0.0.1:9050 https://check.torproject.org/api/ip"
fi

echo ""
echo "=== Done ==="
echo "Tor SOCKS5  : 127.0.0.1:9050"
echo "Tor DNS     : 0.0.0.0:5353"
echo "redsocks    : 127.0.0.1:12345 → Tor"
echo "WG public key: $(cat $DIR/keys/wg_public.key 2>/dev/null || echo 'see wg0.conf')"
echo ""
echo "In the dashboard, set any device to 'Tor' or 'VPN' routing to activate."
