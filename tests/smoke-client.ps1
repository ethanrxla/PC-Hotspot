# Offline checks for the client script. Never send DNS traffic.
$ErrorActionPreference = 'Stop'
function Get-NetIPConfiguration {
    @{IPv4DefaultGateway = @{NextHop = '192.168.137.1'}}
}
function Resolve-DnsName($Name, $Type, $Server, [switch]$TcpOnly, [switch]$DnsOnly,
                         [switch]$NoHostsFile, [switch]$QuickTimeout) {
    $queries.Add("$Server $TcpOnly $Name $Type")
    $address = '192.0.2.1'
    switch ($Name) {
        'example.com.' { if ($scenario -eq 'outage') { return } }
        'blocked.example.' {
            if ($scenario -ne 'leak' -or !$TcpOnly -or $Server -ne '8.8.8.8') {
                $address = if ($Type -eq 'A') { '0.0.0.0' } else { '::' }
            }
        }
        'www.google.com.' {
            if ($scenario -ne 'rewrite') {
                [pscustomobject]@{Section='Answer'; Name='www.google.com'; NameHost='forcesafesearch.google.com'}
            }
        }
        'use-application-dns.net.' {
            if ($scenario -eq 'timeout') { throw 'DNS timeout' }
            if ($scenario -ne 'canary') { Write-Error 'NXDOMAIN' -ErrorId DNS_ERROR_RCODE_NAME_ERROR }
        }
        default { throw 'Unexpected query' }
    }
    [pscustomobject]@{Section='Answer'; IPAddress=$address}
}
foreach ($scenario in 'ok','outage','leak','rewrite','timeout','canary') {
    $queries = [Collections.Generic.List[string]]::new()
    $failed = $false
    try { $null = & "$PSScriptRoot\..\scripts\smoke-client.ps1" -Blocked blocked.example }
    catch {
        if ($scenario -eq 'ok') { throw }
        $failed = $true
    }
    if ($scenario -eq 'ok') {
        if (@($queries | Sort-Object -Unique).Count -ne 20) { throw 'Missing query coverage' }
    } elseif (!$failed) { throw "False pass for $scenario" }
}
'Client smoke script passed all six offline scenarios.'
