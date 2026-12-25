#requires -Version 7.0
param([Parameter(Mandatory)][string]$Local, [switch]$Preview)
$ErrorActionPreference = 'Stop'
$extension = & "$PSScriptRoot/extension-path.ps1" -Local $Local
$root = Split-Path -LiteralPath $extension

# Read all inputs before changing a browser's existing extension or host.
$files = [ordered]@{}
$exe = Join-Path $root 'ReadSelection.exe'
$files[$exe] = [IO.File]::ReadAllBytes("$PSScriptRoot/../build/bin/ReadSelection.exe")
$manifest = Get-Content -Raw -LiteralPath "$PSScriptRoot/native-host.json" | ConvertFrom-Json
$manifest.path = $exe
$files[(Join-Path $root 'native-host.json')] = [Text.Encoding]::UTF8.GetBytes(($manifest | ConvertTo-Json))
foreach ($name in 'background.js', 'options.html', 'options.js', 'icon-16.png', 'icon-32.png',
        'icon-48.png', 'icon-128.png', 'manifest.json') {
    $files[(Join-Path $extension $name)] = [IO.File]::ReadAllBytes("$PSScriptRoot/extension/$name")
}

if ($Preview) { return $extension }
$null = [IO.Directory]::CreateDirectory($extension)
# Publish the manifest last. If a browser locks a file mid-update, undo the
# completed replacements and remove only the files added by this attempt.
$pending = Join-Path $root ([IO.Path]::GetRandomFileName())
$backups = @{}
try {
    foreach ($path in $files.Keys) {
        [IO.File]::WriteAllBytes($pending, $files[$path])
        $backup = $null
        if ([IO.File]::Exists($path)) {
            $backup = Join-Path $root ([IO.Path]::GetRandomFileName())
            [IO.File]::Replace($pending, $path, $backup)
        } else {
            [IO.File]::Move($pending, $path)
        }
        $backups[$path] = $backup
    }
} catch {
    foreach ($path in $backups.Keys) {
        if ($backups[$path]) { [IO.File]::Move($backups[$path], $path, $true) }
        else { [IO.File]::Delete($path) }
    }
    throw
} finally {
    [IO.File]::Delete($pending)
}
foreach ($backup in $backups.Values) {
    if ($backup) { [IO.File]::Delete($backup) }
}
Write-Output $extension
