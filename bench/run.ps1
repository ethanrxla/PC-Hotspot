param([string]$DataDir = "$env:ProgramData\PC-Hotspot")
$ErrorActionPreference = 'Stop'
$DataDir = (Resolve-Path -LiteralPath $DataDir).Path

function Get-FeedHashes {
    (Get-ChildItem -LiteralPath $DataDir -Filter '*.list' | Sort-Object Name |
        Get-FileHash -Algorithm SHA256).Hash -join ''
}

function Invoke-Measured($exe, $arguments) {
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $exe
    $info.Arguments = $arguments
    $info.WorkingDirectory = $pwd.Path
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $proc = [Diagnostics.Process]::Start($info)
    try {
        $stdout = $proc.StandardOutput.ReadToEndAsync()
        $stderr = $proc.StandardError.ReadToEndAsync()
        while (!$proc.WaitForExit(1000)) {
            $samples.Add($cpu.NextValue())
        }
        $output = $stdout.Result + $stderr.Result
        if ($proc.ExitCode) { throw "$exe failed $output" }
        Read-Result $output
    } finally {
        $proc.Dispose()
    }
}

function Read-Result($output) {
    $line = $output -join ' '
    Write-Host $line
    $values = @{}
    foreach ($match in [regex]::Matches($line, '([\w/]+)=(\d+)')) {
        $values[$match.Groups[1].Value] = [long]$match.Groups[2].Value
    }
    foreach ($key in 'domains/s','cache/s','hellos/s','rss_bytes') {
        if ($values[$key] -le 0) { throw "Missing or invalid $key" }
    }
    if ($values.feeds -ne 13 -or $values.domain_feeds -ne 9 -or $values.hits -lt 2000000) {
        throw 'Feed or hit count mismatch'
    }
    return $values
}

function Get-Stats($runs, $key) {
    $v = @($runs | ForEach-Object { $_[$key] } | Sort-Object)
    return @{median=$v[2]; range="$($v[2]) [$($v[0])-$($v[4])]"}
}

Push-Location "$PSScriptRoot\.."
try {
    (Get-CimInstance Win32_Processor).Name
    python -I -V
    blood --version
    $before = Get-FeedHashes
    if ($before.Length -ne 13*64) { throw 'Expected exactly 13 .list files' }
    $native = @()
    $python = @()
    $cpu = New-Object Diagnostics.PerformanceCounter('Processor','% Processor Time','_Total')
    $null = $cpu.NextValue()
    $samples = New-Object 'Collections.Generic.List[float]'
    for ($attempt = 1; $native.Count -lt 5; $attempt++) {
        if ($attempt -gt 15) { throw 'Machine too busy for five pairs' }
        $samples.Clear()
        Start-Sleep 1
        $samples.Add($cpu.NextValue())
        Write-Host "Attempt $attempt"
        $b = Invoke-Measured "$pwd\build\pc-hotspot.exe" "bench $([char]34)$DataDir$([char]34)"
        $p = Invoke-Measured 'python.exe' "-I bench\python\bench.py $([char]34)$DataDir$([char]34)"
        if ($b.hits -ne $p.hits -or $p['indexed/s'] -le 0) { throw 'Python parity failed' }
        if ((Get-FeedHashes) -ne $before) { throw 'Feed snapshot changed' }
        $load = $samples | Measure-Object -Average -Maximum
        Write-Host ('CPU mean {0:F1}% max {1:F1}%' -f $load.Average,$load.Maximum)
        if ($load.Maximum -gt 45) {
            Write-Host 'Busy, repeating both runs'
            continue
        }
        $native += $b
        $python += $p
    }
    $cpu.Dispose()
    'Metric | Blood median [min-max] | Python median [min-max] | Blood/Python'
    foreach ($key in 'domains/s','cache/s','hellos/s','rss_bytes','indexed/s') {
        $ref = if ($key -eq 'indexed/s') { 'domains/s' } else { $key }
        $b = Get-Stats $native $ref
        $p = Get-Stats $python $key
        '{0} | {1} | {2} | {3:F3}' -f $key,$b.range,$p.range,($b.median / $p.median)
    }
} finally {
    Pop-Location
}
