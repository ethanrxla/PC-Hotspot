#requires -Version 5.1
# Run only on a Windows client connected to the temporary hotspot.
param([Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9.-]+\.[A-Za-z0-9-]+$')][string]$Blocked)
$ErrorActionPreference = 'Stop'
$gateway = '192.168.137.1'
if (!(Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway.NextHop -contains $gateway })) {
    throw 'Connect this client to the temporary hotspot first.'
}

function Get-Answers($Name, $Type, $Server, $Tcp) {
    Resolve-DnsName -Name "$Name." -Type $Type -Server $Server -TcpOnly:$Tcp -DnsOnly -NoHostsFile -QuickTimeout |
        Where-Object Section -eq Answer
}

foreach ($server in $gateway, '8.8.8.8') {
    foreach ($tcp in $false, $true) {
        $route = "$server (TCP only = $tcp)"
        $control = @(Get-Answers 'example.com' A $server $tcp | Where-Object IPAddress)
        if (!$control.Count -or $control.IPAddress -contains '0.0.0.0') { throw "Control lookup failed via $route" }
        foreach ($type in 'A', 'AAAA') {
            $zero = if ($type -eq 'A') { '0.0.0.0' } else { '::' }
            $result = @(Get-Answers $Blocked $type $server $tcp | Where-Object IPAddress)
            if (!$result.Count -or @($result | Where-Object IPAddress -ne $zero).Count) {
                throw "Expected only blocked $type answers via $route"
            }
        }
        $google = @(Get-Answers 'www.google.com' A $server $tcp)
        $aliases = @($google | Where-Object {
            $_.Name -eq 'www.google.com' -and $_.NameHost -eq 'forcesafesearch.google.com'
        })
        if (!$aliases.Count -or !($google | Where-Object IPAddress) -or $google.IPAddress -contains '0.0.0.0') {
            throw "Missing Google SafeSearch alias or address via $route"
        }
        try {
            $null = Get-Answers 'use-application-dns.net' A $server $tcp
            throw "Expected Firefox canary NXDOMAIN via $route"
        } catch {
            if ($_.FullyQualifiedErrorId -notlike 'DNS_ERROR_RCODE_NAME_ERROR,*') { throw }
        }
        Write-Output "DNS control, block, SafeSearch and Firefox canary passed via $route"
    }
}
Write-Output 'Confirm host logs and counters. Test Firefox secure DNS and VPN clients separately.'
