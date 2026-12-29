# WireGuard routing on Windows

Run `scripts\fetch-deps.ps1 -WireGuard` in addition to the ordinary dependency setup. Install stable x64 MSVC Rust and Cargo first. Cargo verifies source checksums from `native/wg/Cargo.lock`. The script builds the in-process DLL, verifies the upstream BoringTun license and stages both under `build`. Keep both files beside the engine. The scheduled-task installer includes them if staged.

Place up to 16 single-peer UTF-8 WireGuard client profiles under `%ProgramData%\PC-Hotspot\wg` in the private engine directory. Restrict access to administrators and SYSTEM. Use a distinct client key for each active profile. Names before `.conf` are 1–32 ASCII letters, digits, underscores or hyphens. Use the named routes on the device page or sign-in page. The existing automatic VPN default follows the first enumerated profile. Use a named device route when the choice must stay fixed.

Each profile needs an Interface PrivateKey, IPv4 Address and IPv4 DNS server, plus a Peer PublicKey, Endpoint with port and AllowedIPs covering the DNS server and desired destinations. The first IPv4 address and DNS server are used. MTU defaults to 1420 and accepts 576–1500. PresharedKey, PersistentKeepalive and endpoint hostnames are supported. Hostname bootstrap uses Windows DNS off the capture thread. Scripts and multiple peers are rejected. No routes, adapters or DNS settings are installed.

The engine polls profiles every second. A real handshake enables the profile. The worker refreshes after 30 seconds and marks a session unavailable at 45 seconds without a new handshake. No traffic falls back to Direct during retries. Tailscale and DERP remain direct. DHCP and the gateway portal stay local.

Blood tracks up to 4096 mappings per profile, checks the device and route again on replies, and clamps TCP MSS in both directions. Only IPv4 TCP and UDP are carried. Unsupported protocols, fragments, IPv4 options and oversized packets are dropped. Both client DNS transports use filtered UDP queries inside the tunnel. Truncated upstream responses have no in-tunnel TCP retry. The direct resolver and cache are never used for these queries.

## Verification

Run `blood test` at the root and separately in `dashboard` with distinct Blood databases. Run `cargo test --release --locked --manifest-path native/wg/Cargo.toml` for the parser. The ignored echo test requires a disposable userspace WireGuard peer with PSK, a client address of `192.0.2.2`, DNS at `192.0.2.1` and AllowedIPs of `192.0.2.0/24`. The peer swaps the inner IPv4 addresses and UDP ports and echoes the payload. Set `WG_ECHO_CONFIG` to the temporary client profile path and add `-- --include-ignored --nocapture`. Remove both keys and the peer afterward.

For a live check in a maintenance window, use one engine and the browser dashboard. Keep one control device on Direct. Select the named profile on a second device and compare public egress, profile DNS logs, SafeSearch, blocked domains, device VPN blocking and Tailscale connectivity. Disconnect the remote peer, check that only this device loses internet, wait for the timeout note and restore the peer. Check that a fresh handshake restores service and that the PC and control device retained their original egress throughout.
