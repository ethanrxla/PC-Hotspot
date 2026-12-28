param([string]$BloodSource = 'D:\tools\blood')
$ErrorActionPreference = 'Stop'
$dest = Join-Path (Split-Path -Parent $PSScriptRoot) 'build\web'
$null = New-Item $dest -ItemType Directory -Force
Copy-Item "$PSScriptRoot\..\web\*" $dest
$js = Join-Path $BloodSource 'pkg\ui\web\js'
foreach ($name in 'abi','editor','render','trap','window','host') {
    $source = [IO.File]::ReadAllText("$js\$name.js")
    if ($name -eq 'window') {
        $source = $source.Replace('  const planes = {', "  queueMicrotask(() => connect(e, handle, () => window.dispatchEvent(new Event('resize'))))`n  const planes = {")
        $source = "import {connect} from './bridge.js'`n" + $source
    }
    if ($name -eq 'host') {
        $source = $source.Replace("import { load, renderer } from './render.js'", "import {load} from './render.js'`nimport {renderer} from './bridge.js'")
        $source = $source.Replace("listen(window, 'resize', resize)", "listen(window, 'resize', () => { resize(); send() })")
    }
    [IO.File]::WriteAllText("$dest\$name.js", $source, [Text.UTF8Encoding]::new($false))
}
