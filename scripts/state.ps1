# Replace atomically so that a polling engine never reads a partial lease table.
function Write-HotspotBytes([string]$Path, [byte[]]$Data) {
    $tmp = "$Path.$([guid]::NewGuid()).tmp"
    try {
        [IO.File]::WriteAllBytes($tmp, $Data)
        if (![IO.File]::Exists($Path)) { [IO.File]::Move($tmp, $Path); return }
        for ($i = 0; ; $i++) {
            try { [IO.File]::Replace($tmp, $Path, [NullString]::Value); return }
            catch [IO.IOException] {
                if ($i -ge 4) { throw }
                Start-Sleep -Milliseconds 20
            }
        }
    } finally {
        if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) }
    }
}

function Write-HotspotJson([string]$Path, $Value) {
    $json = ConvertTo-Json -InputObject $Value -Compress -Depth 4
    Write-HotspotBytes $Path ([Text.Encoding]::UTF8.GetBytes($json))
}

function Get-WifiDirectIndexes {
    Get-NetAdapter -IncludeHidden -ErrorAction Stop |
        Where-Object { $_.ComponentID -like '*\vwifimp_wfd' -and $_.InterfaceIndex -gt 0 } |
        ForEach-Object { [uint32]$_.InterfaceIndex }
}
