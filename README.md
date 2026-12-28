# PC-Hotspot for Windows

PC-Hotspot monitors devices connected to Windows Mobile Hotspot. Tell users before they join. The engine records device identifiers, DNS names, visible TLS server names, decisions and matching rules locally in the administrator-only ProgramData directory. Logs rotate after seven days by default. DNS queries for allowed names go to Cloudflare Families. No request logs are uploaded.

![WebGL2 dashboard with synthetic data](docs/web.png)

## Build

Use 64-bit Windows 11, a Mobile Hotspot capable Wi-Fi adapter, Ethernet uplink, Direct3D 12, Blood 0.0.26, LLVM with lld-link and wasm-ld, MSVC Build Tools and Windows SDK. Blood for Windows is experimental. Use a trusted checkout of [Blood](https://github.com/anomalyco/blood) for its browser host modules. Run from the project root in PowerShell.

```powershell
$env:Path = "D:\Blood\bin;D:\LLVM\bin;$env:Path"
$env:BLOOD_CC = 'D:\LLVM\bin\clang.exe'
$env:TEMP = $env:TMP = 'D:\blood-cache'
New-Item -ItemType Directory -Force $env:TEMP,build\web | Out-Null
.\scripts\fetch-deps.ps1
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
.\scripts\web-assets.ps1 -BloodSource D:\tools\blood
.\build\dashboard.exe --demo
```

The dependency script verifies the official WinDivert 2.2.2-A archive and extracts its driver, DLL and LGPL-3 license to build. Keep the license with those files.

## First run

Use an elevated 64-bit Windows PowerShell in the checkout root. Turn off Mobile Hotspot first. Set a network name of up to 32 UTF-8 bytes and an 8–63 character printable ASCII password. Use the private prompt below before starting the engine. Windows DPAPI protects the saved credentials for SYSTEM and the folder ACL restricts access.

```powershell
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$secret = Read-Host 'Hotspot password' -AsSecureString
try {
    @{ssid=(Read-Host 'Network name');password=[Net.NetworkCredential]::new('', $secret).Password} |
        ConvertTo-Json -Compress | powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\hotspot.ps1 configure
} finally { $secret.Dispose() }
.\build\pc-hotspot.exe run
```

Wait for the first feed download. From another elevated window run `build\dashboard.exe` or open [the loopback dashboard](http://127.0.0.1:9090/). Enter the current contents of `%ProgramData%\PC-Hotspot\admin.token` in the browser. Keep this bearer token private. It changes on each start. Use `/?demo` for synthetic data. The password field in Settings currently displays typed characters. Only use it in private. Changes to credentials take effect on restart.

For unattended startup, stop the manual instance, verify sharing has stopped and run the following from a trusted build.

```powershell
.\scripts\install-task.ps1
Start-ScheduledTask -TaskName PC-Hotspot
```

Settings enables or disables the installed SYSTEM task. Remove it with `scripts\uninstall-task.ps1`. The watchdog stops sharing on engine failure. Check the last watchdog report with `build\pc-hotspot.exe status` if the browser disconnects.

## Coverage and limits

New clients use filtered mode. Per-device allows take priority over denies. Strict mode restricts domains to the allowlist. Off exempts a device. The resolver intercepts DNS, enforces SafeSearch and strips HTTPS/SVCB. HaGeZi, OISD and StevenBlack feeds cover adult and bypass names. X4B, Tor exit and DoH address lists supplement port and TLS ClientHello checks. Filtered UDP 443 is dropped to force TCP fallback. Lists refresh daily with last-good caching. Only add trusted public HTTPS domain lists without embedded credentials. Custom text feeds need a final newline.

Only clients on this PC hotspot are covered. Keep the Xfinity Wi-Fi password private. No packet flag identifies adult content. Disguised VPNs over 443, cellular data and content on allowed sites can bypass these controls. Use Screen Time, Family Link or Microsoft Family on devices too.

See [verification and benchmark procedure](notes/engine-verification.md). Full-list throughput and RSS are pending verification. Python performance was not compared. [Last Python version](https://github.com/ethanrxla/PC-Hotspot/commit/c2be861). Phase 2 covers Tor and WireGuard routing, the Discord bot and AI traffic analysis.
