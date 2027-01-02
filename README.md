# PC-Hotspot for Windows

PC-Hotspot monitors devices connected to Windows Mobile Hotspot. Tell users before they join. The engine records device identifiers, DNS names, visible TLS server names, decisions and matching rules locally in the administrator-only ProgramData directory. Logs expire after seven days by default. Each daily file resets at 8 MiB. The dashboard reads at most the last 128 KiB per day and shows up to 200 records. Failed request writes increment log_errors without changing filtering. If critical state or heartbeat writes fail, the engine stops sharing. Allowed DNS queries use Cloudflare Families on Direct and the portal. Tor clients use Tor's resolver. No request logs are uploaded.

See [hotspot connectivity and filtering](docs/filtering.md) for device checks, domain sources and tunnel behavior.

## Analyze locally

Open **Requests → Analyze locally**. Enter a question or choose a suggestion and press **Ask**. The page shows the read-only calls and the answer. Stop cancels the current job. Treat answers as suggestions and check the results before acting. If your question includes a domain, you can copy it into the Firewall form as a draft block. Check the scope and click **Add rule** to save it.

The engine requires Ollama on this PC at `127.0.0.1:11434` with the local `qwen2.5-coder:3b` Q4_K_M weights pinned in `src/analyze.blood`. Missing or different weights, remote models, redirects and unavailable memory counters cause a refusal. The engine never installs a model. It checks for at least 8 GiB of available RAM and 6 GiB of free NVIDIA GPU memory on device 0 before loading, reserving 4 GiB for the model. Each job has 45 seconds, three tool calls, a 4096-token context and 160 generated tokens per turn. The model stays warm for about a minute.

Request counts cover the dashboard sample of up to 200 recent events. The two search tools can filter by exact site, and one includes only blocks. Device names, rule details, request examples and nearby frequencies are bounded samples. Traffic totals come from the hotspot adapter. Questions and answers stay in engine memory and the latest result is shared with authenticated admins. Use `?demo&page=analyze` for sample answers without Ollama.

## Build

Use 64-bit Windows 11, a Mobile Hotspot capable Wi-Fi adapter, Ethernet uplink, Direct3D 12, Blood 0.0.26, LLVM with lld-link and wasm-ld, MSVC Build Tools and Windows SDK. Blood for Windows is experimental. The dashboard's `ui` and `ui.web` packages come from the fork [ethanrxla/blood](https://github.com/ethanrxla/blood) (branch `ui/text-selection`, [PR](https://github.com/ethanrxla/blood/pull/1)), which adds text selection and copy to Blood's UI on top of 0.0.26. `dashboard/package.blood` pins them with `.Git { url, rev, path }` and `package.lock` records the commit. The browser host JS (`build/web/*.js`) must come from a checkout of that same commit. Run from the project root in PowerShell.

```powershell
git clone -b ui/text-selection https://github.com/ethanrxla/blood D:\agent-wt\blood-select
git -C D:\agent-wt\blood-select checkout b839be26fd1b08fb548c30110f6b8011c8b02d76
```

```powershell
$env:Path = "D:\Blood\bin;D:\LLVM\bin;$env:Path"
$env:BLOOD_CC = 'D:\LLVM\bin\clang.exe'
$env:TEMP = $env:TMP = 'D:\blood-cache'
New-Item -ItemType Directory -Force $env:TEMP,build\web | Out-Null
.\scripts\fetch-deps.ps1
# Optional WireGuard transport, requires Rust stable x64 MSVC and Cargo
.\scripts\fetch-deps.ps1 -WireGuard
$env:BLOOD_DB = 'D:\blood-cache\engine'
blood test
blood check
blood lint
blood build -o build\pc-hotspot.exe
Push-Location dashboard
$env:BLOOD_DB = 'D:\blood-cache\dashboard'
blood test
blood check
blood lint
blood build dashboard.main -o ..\build\dashboard.exe
blood build --target wasm32-unknown-unknown --emit cdylib -o ..\build\web\surface.wasm
Pop-Location
.\scripts\web-assets.ps1 -BloodSource D:\agent-wt\blood-select
.\build\dashboard.exe --demo
```

The dependency script verifies the official WinDivert 2.2.2-A archive and extracts its driver, DLL and LGPL-3 license to build. Keep the license with those files.

## First run

Use an elevated 64-bit Windows PowerShell in the checkout root. Start with Mobile Hotspot off and no clients connected. The watchdog attempts to start sharing only after the capture queues are guarded. Windows ICS initialization can fail with WinDivert loaded. If it fails, verify sharing is off and inspect the watchdog status before retrying. Do not enable unguarded sharing to work around this. Adoption of an already running hotspot cannot protect traffic before capture starts. Set a network name of up to 32 UTF-8 bytes and an 8–63 character printable ASCII password. Use the private prompt below before starting the engine. Windows DPAPI protects the saved credentials for SYSTEM and the folder ACL restricts access.

```powershell
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$secret = Read-Host 'Hotspot password' -AsSecureString
try {
    @{ssid=(Read-Host 'Network name');password=[Net.NetworkCredential]::new('', $secret).Password} |
        ConvertTo-Json -Compress | powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\hotspot.ps1 configure
} finally { $secret.Dispose() }
.\build\pc-hotspot.exe run
```

Wait for the first feed download. From another elevated window run `build\dashboard.exe` or open [the loopback dashboard](http://127.0.0.1:9090/). Enter the current contents of `%ProgramData%\PC-Hotspot\admin.token` in the browser. Keep this bearer token private. The first upgrade rotates any token previously used in cookies. The browser remembers a separate credential in local storage for this exact origin. Clear site data to forget this browser. Delete `browser.token` from the same directory as `admin.token` to revoke remembered sessions immediately, then restart to rotate both credentials. Use `/?demo` for synthetic data. Apply & Restart Hotspot in Network Settings saves the credentials and asks the watchdog to stop and start sharing.

For unattended startup, stop the manual instance, verify sharing has stopped and run the following from a trusted build.

```powershell
.\scripts\install-task.ps1
Start-ScheduledTask -TaskName PC-Hotspot
```

Settings enables or disables the installed SYSTEM task. Remove it with `scripts\uninstall-task.ps1`. The watchdog stops sharing on engine failure. Check the last watchdog report with `build\pc-hotspot.exe status` if the browser disconnects.

## Dashboard

The dashboard is a Blood port of the original Python templates: Overview, Devices, Traffic, Spectrum, Requests, Network Settings and Routing Settings, plus the captive portal, its done page and the token sign-in. All pages, state, requests, the Traffic chart geometry, the WebGL2 shaders and the animated background are Blood (`dashboard/*.blood`). The browser build compiles the same view code to `surface.wasm`; `web/bridge.js` only passes bytes, makes the fetches Blood queues and issues the WebGL2 draw calls. The native window (`build\dashboard.exe`) uses the same view code. Use `--demo --page=traffic` or `/?demo&page=traffic` to open a page (`devices`, `traffic`, `requests`, `network`, `settings`, `portal`, `login`).

In the browser you can select dashboard text such as Requests rows, device names, IPs and domains. Drag to select, double-click for a word, triple-click for a whole cell, Ctrl+A to select everything and Escape to clear. Copy with Ctrl+C or by right-clicking the selection and choosing Copy. Selection and highlighting are done in Blood (`ui.TextSelect` in the fork). JavaScript only measures glyph widths and writes the copied text to the clipboard.

Windows Mobile Hotspot does not report per-device signal or download bytes, and apps cannot set its channel. Those cells show a dash. Per-device upload bytes come from the engine's packet counters, hotspot totals and throughput from the ICS adapter statistics. The gateway serves the sign-in page at http://192.168.137.1/portal. WireGuard profile setup and verification are described in [WireGuard routing](docs/wireguard.md).

### Spectrum

The Spectrum page draws the Wi-Fi networks the PC can hear as a 3D scene: channel across, signal strength up, and the last 24 sweeps behind. Drag to rotate. The engine reads the list Windows already keeps (`native/wlan.c`, `src/spectrum.blood`) and Windows refreshes it about once a minute. Scan now asks for an extra sweep, at most one every eight seconds, because the hotspot shares the radio. A Wi-Fi card reports networks, not raw radio energy, so Bluetooth, cellular and other sources are not shown. Windows must allow desktop apps to use Location services. Names and addresses of nearby networks stay in `%ProgramData%\PC-Hotspot\spectrum.json`.

## Optional Tor routing

Run `.\scripts\fetch-deps.ps1 -Tor` from the checkout before installing. Keep the verified `build\tor` directory beside the engine, including the licence files. The installer stages it when present. The engine owns the child in a kill-on-close Windows job and stores its state under `%ProgramData%\PC-Hotspot\tor`. Loopback ports 39050 (SOCKS) and 39053 (DNS) must be free. The dashboard and portal show bootstrap progress. A saved Tor route stays blocked during restart.

Only the selected client's IPv4 TCP and filtered DNS A lookups use Tor. Other DNS types return no data. Client DNS uses authenticated SOCKS RESOLVE so the device's circuit isolation also covers DNS. Tailnet ranges, Tailscale services and listed DERP relay exceptions still apply. Public peer UDP follows route policy and may require relay fallback on restricted routes. These exceptions remain available before sign-in, as do local DHCP and the gateway page. Other UDP and IPv6 are blocked. Local filtering and request logs still apply. This does not give a browser Tor Browser's fingerprint protection.

The engine terminates TCP in the packet path without a proxy listener on the hotspot interface. It limits the pool to 512 flows and each direction to 65,535 queued bytes per flow. Gaps prompt a cumulative ACK and the sender retransmits. The browser dashboard's Tor check queries check.torproject.org through SOCKS. Verify the phone independently after choosing Tor.

| | |
|---|---|
| ![Overview](docs/overview.png) | ![Devices](docs/devices.png) |
| ![Traffic](docs/traffic.png) | ![Requests](docs/requests.png) |
| ![Network Settings](docs/network-settings.png) | ![Routing Settings](docs/routing-settings.png) |
| ![Captive portal](docs/captive-portal.png) | ![Portal done](docs/portal-done.png) |
| ![Sign in](docs/login.png) | |

Screenshots use synthetic demo data.

## Coverage and limits

New clients use filtered mode. Per-device allows take priority over denies. Strict mode restricts domains to the allowlist. Off exempts a device. The resolver intercepts DNS, enforces SafeSearch and strips HTTPS/SVCB. HaGeZi, OISD, StevenBlack and Bon-Appetit feeds cover adult and bypass names. X4B, Tor exit and DoH address lists supplement port and TLS ClientHello checks. The engine blocks filtered UDP 443 and sends rate-limited rejections to known IPv4 hotspot clients so they can retry over TCP. Lists refresh daily with last-good caching. Only add trusted public HTTPS domain lists without embedded credentials. Custom text feeds need a final newline.

Only clients on this PC hotspot are covered. Keep the Xfinity Wi-Fi password private. No packet flag identifies adult content. Disguised VPNs over 443, cellular data and content on allowed sites can bypass these controls. Use Screen Time, Family Link or Microsoft Family on devices too.

See [verification and benchmark procedure](notes/engine-verification.md). Full-list throughput and RSS are pending verification. Python performance was not compared. [Last Python version](https://github.com/ethanrxla/PC-Hotspot/commit/c2be861).
