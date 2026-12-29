# WinDivert 2.2.2-A, Basil / basil00 and contributors, LGPL-3.0.
# https://github.com/basil00/WinDivert/releases/tag/v2.2.2
# Upstream checksum https://github.com/basil00/WinDivert/issues/411
[CmdletBinding()]
param([switch]$Tor)
$ErrorActionPreference = 'Stop'
$build = Join-Path (Split-Path -Parent $PSScriptRoot) 'build'
$null = New-Item -Force -Type Directory -Path $build
function New-DownloadDirectory {
    (New-Item -Type Directory -Path (Join-Path $build ([guid]::NewGuid().ToString()))).FullName
}
if ($Tor) {
    # https://dist.torproject.org/torbrowser/16.0.4/sha256sums-signed-build.txt
    $dir = New-DownloadDirectory
    $archive = Join-Path $dir 'bundle.tar.gz'
    $sha = 'a604c095282582fb7a466a47c945715f0ea148cbe8bbfe71a070970c702dbbd9'
    & "$env:SystemRoot\System32\curl.exe" -q --fail --silent --show-error --location --proto '=https' --max-time 180 --output $archive 'https://dist.torproject.org/torbrowser/16.0.4/tor-expert-bundle-windows-x86_64-16.0.4.tar.gz'
    if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $sha) { throw 'Tor bundle download or checksum failed' }
    & "$env:SystemRoot\System32\tar.exe" -xf $archive -C $dir tor/tor.exe docs/tor.txt docs/libevent.txt docs/openssl.txt docs/zlib.txt
    if ($LASTEXITCODE -ne 0) { throw 'Tor extraction failed' }
    $target = Join-Path $build 'tor'
    $null = New-Item -Force -Type Directory -Path $target
    Copy-Item "$dir\tor\tor.exe","$dir\docs\*.txt" -Destination $target -Force
    Write-Output 'Tor Expert Bundle x64 verified and staged with licences.'
}
$archive = Join-Path (New-DownloadDirectory) 'WinDivert-2.2.2-A.zip'
$sha = '63cb41763bb4b20f600b6de04e991a9c2be73279e317d4d82f237b150c5f3f15'
if (!(Test-Path -LiteralPath $archive) -or (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $sha) {
    & "$env:SystemRoot\System32\curl.exe" -q --fail --silent --show-error --location --proto '=https' --max-time 120 --output $archive 'https://github.com/basil00/WinDivert/releases/download/v2.2.2/WinDivert-2.2.2-A.zip'
    if ($LASTEXITCODE -ne 0) { throw 'WinDivert download failed' }
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $sha) { throw 'WinDivert checksum mismatch' }
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($archive)
try {
    $files = @{ 'LICENSE' = 'WinDivert-LICENSE.txt'; 'x64/WinDivert.dll' = 'WinDivert.dll'; 'x64/WinDivert64.sys' = 'WinDivert64.sys' }
    foreach ($entry in $files.Keys) {
        $file = $zip.GetEntry("WinDivert-2.2.2-A/$entry")
        if (!$file) { throw "Missing $entry" }
        [IO.Compression.ZipFileExtensions]::ExtractToFile($file, (Join-Path $build $files[$entry]), $true)
    }
} finally { $zip.Dispose() }
Write-Output 'WinDivert x64 verified and staged beside the engine. No driver was loaded.'
