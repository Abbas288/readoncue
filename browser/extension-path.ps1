param([Parameter(Mandatory)][string]$Local)
$ErrorActionPreference='Stop'
$roots = @(
    Join-Path $Local 'Claude-uppläsning\webb'
    Join-Path $Local 'Claude Reader\browser'
    Join-Path $Local 'Read on Cue\browser'
)

# Browsers remember the unpacked extension path, which can differ from the
# player's data directory. Prefer a real installation over an empty folder.
$fallback = $null
foreach ($root in $roots) {
    if (!(Test-Path -LiteralPath $root -PathType Container)) { continue }
    foreach ($name in 'tillagg', 'extension') {
        $path = Join-Path $root $name
        if (Test-Path -LiteralPath "$path\manifest.json" -PathType Leaf) { return $path }
        if (!$fallback -and (Test-Path -LiteralPath $path -PathType Container)) { $fallback = $path }
    }
    if (!$fallback) { $fallback = Join-Path $root 'extension' }
}
if ($fallback) { return $fallback }
foreach ($root in $roots) {
    if (Test-Path -LiteralPath (Split-Path -LiteralPath $root) -PathType Container) {
        return Join-Path $root 'extension'
    }
}
Join-Path $roots[-1] 'extension'
