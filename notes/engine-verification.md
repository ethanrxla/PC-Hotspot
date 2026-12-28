# Windows engine verification

Run from the checkout root in elevated 64-bit Windows PowerShell. Keep the Blood store, TEMP and TMP on D:. Set BLOOD_CC to the installed Clang executable.

```powershell
.\scripts\fetch-deps.ps1
blood test
blood check
blood lint
blood build -o build\pc-hotspot.exe
.\tests\watchdog.ps1
.\scripts\smoke-admin.ps1 -Interactive
```

Use a clean configuration with sharing off. The smoke test temporarily starts a monitored network with random session credentials. Keep these private. The script checks the driver, listener, CLI, authorization and policy validation. It kills the engine after the prompt and verifies that the watchdog stops sharing. It does not install a task.

## Second device checklist

Join only the temporary network. Disable cellular fallback during the check. Use a domain from the adult feed for the blocked name. Query DNS only, without opening the site. Copy scripts/smoke-client.ps1 to the Windows client. Run it there with the placeholder replaced. The script checks the gateway and external resolver with normal DNS and forced TCP, including an allowed control lookup, blocked A and AAAA answers, the Google SafeSearch CNAME and the Firefox canary. Check for corresponding host events during each run. A canary result alone cannot verify Firefox secure DNS behavior.

Run `.\tests\smoke-client.ps1` on the host for offline script tests. For manual diagnosis on the client, use the nslookup commands below.

```powershell
$blocked = '<blocked-domain>'
.\smoke-client.ps1 -Blocked $blocked
nslookup -type=A $blocked
nslookup -type=AAAA $blocked
nslookup -type=A $blocked 8.8.8.8
nslookup -vc -type=A $blocked 8.8.8.8
nslookup www.google.com
nslookup forcesafesearch.google.com
nslookup use-application-dns.net
nslookup example.com
```

Expect zero addresses for blocked names, including explicit external UDP and TCP queries. Google should resolve through the forced SafeSearch target. The Firefox canary should return NXDOMAIN. Confirm that an ordinary lookup and HTTPS browsing work. A network outage is not a passing block test.

Check Firefox with secure DNS enabled against a listed provider using its DNS lookup diagnostics. Confirm the blocked name does not resolve to a usable address. Try known working WireGuard and OpenVPN profiles on their standard ports. Verify both fail to establish a tunnel. Restore client settings after the test.

On the host, correlate each action with `build\pc-hotspot.exe log tail` and `build\pc-hotspot.exe status`. Confirm that external DNS and forwarded packet counters increase. If an external query succeeds without an engine event, treat ICS interception as unverified and stop sharing. Keep the logs local. Disconnect the client and finish the smoke prompt.

## Benchmark

Run `build\pc-hotspot.exe bench "$env:ProgramData\PC-Hotspot"` after a complete feed download. Each loop uses one million operations. The domain workload uses generated subdomains of example.com. DNS measures a warm single-entry cache. TLS uses the Schannel fixture. RSS is a working-set sample in the benchmark process, not peak memory during refresh. UDP 443 is dropped for filtered devices to force TCP fallback. No QUIC Initial decryption is performed.
