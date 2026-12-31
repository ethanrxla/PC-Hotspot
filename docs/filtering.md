# Hotspot connectivity and filtering

An active hotspot, a connected client and working internet access are three different checks. Use the [local dashboard](http://127.0.0.1:9090/) on the PC. Keep the admin session, client identifiers and request history private.

1. Confirm that Windows shows the hotspot as on and that Devices shows a client with an IPv4 address. If the phone shows a connection while Windows sees zero clients, check that the phone is on the expected network. Rejoin Wi-Fi and check the router address. This installation uses 192.168.137.1.
2. If the client needs to sign in, open [the local portal](http://192.168.137.1/portal) on the phone. Check the selected route in the dashboard. A ready WireGuard profile and a running Tor process do not tell you which route a device is using.
3. With mobile data off, open a fresh allowed page on the phone and check for new traffic. Test a blocked name by DNS only using the [second device checklist](../notes/engine-verification.md). Verify the matching rule. Repeat separately for Direct, WireGuard and Tor. Never turn off filtering or switch a tunnel to Direct as a recovery step.
4. Compare the times of any drops with WLAN-AutoConfig events and the watchdog reason. A client ending its security session differs from Windows stopping the hosted network. Avoid restarting a healthy access point for a single DNS failure.

## Run a local filter check

Run `pc-hotspot.exe verify-filter` from an elevated terminal with a build that includes the verifier. It reads the installed list cache and saved policies without changing the running hotspot. Profile 0 is the default. The remaining rows follow the order of saved profiles and omit identifiers.

The check constructs DNS A and AAAA queries in memory and tests the visible TLS hostname policy. It expects eight Gmail hostnames to pass and six adult hostnames to receive zero-address DNS answers and a blocked TLS verdict. No sample sites are contacted. A deliberate exception or a stricter profile can change these results. Exit 0 means all expectations passed, 1 means a policy differed and 2 means the verifier could not load the required state.

The check does not test Wi-Fi association, a live tunnel handshake, mail delivery or page contents. Compare the results with Requests and the current device route.

## What the engine checks

A fresh DHCP acknowledgement temporarily fills a missing IPv4 address during device discovery. The bridge lasts 15 seconds and preserves device details. A listed address takes precedence. Filtering checks DNS and visible TLS names. It cannot classify content within a shared HTTPS hostname. Blocked UDP/443 on an identified IPv4 hotspot client can receive a rate-limited port-unreachable reply to let a client retry with TCP. Client behavior varies.

The engine uses selected [StevenBlack extension lists](https://github.com/StevenBlack/hosts/tree/master/extensions/porn) and the supplemental [Bon-Appetit/porn-domains](https://github.com/Bon-Appetit/porn-domains) list, licensed under [CC BY-SA 4.0](https://github.com/Bon-Appetit/porn-domains/blob/main/LICENSE). It reads the current metadata, checks the commit URL, size and row count, normalizes the last newline and indexes the domains locally. It does not import an external allowlist. A failed refresh preserves the previous cache. The supplemental source can be absent at startup.

## Integration choices

| Project | Fit for this installation |
| --- | --- |
| [Mithril](https://github.com/ryanrclewis/mithril), [Pi-hole](https://github.com/pi-hole/pi-hole), [AdGuard Home](https://github.com/AdguardTeam/AdGuardHome) | Compare domain coverage against the existing lists offline. A second DNS service would need a separate listener and tests for each tunnel's resolver path. |
| [Cilium](https://github.com/cilium/cilium), [P4Sentinel](https://github.com/zhh2001/P4Sentinel) | Neither plugs into the current Windows WinDivert path. Revisit for a dedicated gateway with a compatible data plane. |
| [quiche](https://github.com/cloudflare/quiche), [Swift Network Evolution](https://github.com/apple/swift-network-evolution) | Useful for testing how clients retry when HTTP/3 is unavailable. Neither supplies domain filtering. |
| [NetBird](https://github.com/netbirdio/netbird) | A separate network overlay. Introducing it would require reviewing the existing Tailscale exceptions and validating route isolation. |
