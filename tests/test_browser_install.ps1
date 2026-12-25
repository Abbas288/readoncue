#requires -Version 7.0
# Exercise file deployment and preview. Never register the host in HKCU.
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot
$stage = Join-Path $repo 'browser/stage.ps1'
$install = Join-Path $repo 'browser/install.ps1'
$parent = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).Path
$case = Join-Path $parent ('cue-' + [guid]::NewGuid().ToString('N'))
$local = Join-Path $case 'Åsa Smith'
$root = Join-Path $local 'Claude-uppläsning/webb'
$extension = Join-Path $root 'tillagg'

function Get-BrowserSnapshot {
    Get-ChildItem -LiteralPath $root -File -Recurse -Force | Sort-Object FullName | ForEach-Object {
        "$($_.FullName) $((Get-FileHash -LiteralPath $_.FullName).Hash)"
    }
}

function Assert-StageRejected([string]$script, [switch]$Preview) {
    try { $null = & $script -Local $local -Preview:$Preview } catch { return }
    throw 'Expected deployment to fail.'
}

function Get-InstallPreview([string]$profilePath) {
    if (!(Get-Command -Name $install).Parameters.ContainsKey('WhatIf')) {
        throw 'Installer must support a read-only preview.'
    }
    $previous = $env:LOCALAPPDATA
    try {
        $env:LOCALAPPDATA = $profilePath
        & $install -WhatIf
    } finally {
        $env:LOCALAPPDATA = $previous
    }
}

try {
    $null = New-Item -ItemType Directory -Path $extension -Force
    foreach ($name in 'manifest.json', 'options.js', 'custom.txt') {
        Set-Content -LiteralPath "$extension/$name" -Value 'Old version'
    }
    Set-Content -LiteralPath "$root/ReadSelection.exe" -Value 'Old host'
    $before = Get-BrowserSnapshot
    if ((Get-InstallPreview $local) -cne $extension -or (Compare-Object $before (Get-BrowserSnapshot))) {
        throw 'Preview changed the installed extension.'
    }

    # A checkout without compiled helpers must leave the working copy untouched.
    $source = Join-Path $case 'browser'
    $null = New-Item -ItemType Directory -Path $source
    Copy-Item -LiteralPath $stage, "$repo/browser/extension-path.ps1", "$repo/browser/native-host.json",
        "$repo/browser/extension" -Destination $source -Recurse
    Assert-StageRejected "$source/stage.ps1"
    Assert-StageRejected "$source/stage.ps1" -Preview
    if (Compare-Object $before (Get-BrowserSnapshot)) { throw 'Missing host caused a partial update.' }

    # A file locked partway through publication must also roll back earlier replacements.
    $lock = [IO.File]::Open("$extension/options.js", 'Open', 'Read', 'None')
    try { Assert-StageRejected $stage } finally { $lock.Dispose() }
    if (Compare-Object $before (Get-BrowserSnapshot)) { throw 'Locked file caused a partial update.' }

    $fresh = Join-Path $case 'new'
    if ((Get-InstallPreview $fresh) -cne (Join-Path $fresh 'Read on Cue/browser/extension') -or
            (Test-Path -LiteralPath $fresh)) {
        throw 'Preview must report the target without creating files.'
    }
    $installed = & $stage -Local $fresh
    if ($installed -cne (Join-Path $fresh 'Read on Cue/browser/extension') -or
            !(Test-Path -LiteralPath "$installed/manifest.json" -PathType Leaf)) {
        throw 'Fresh installation did not return a usable unpacked extension.'
    }

    if ((& $stage -Local $local) -cne $extension) { throw 'Browser extension path changed.' }
    $exe = Join-Path $root 'ReadSelection.exe'
    $manifest = Get-Content -Raw -LiteralPath "$root/native-host.json" | ConvertFrom-Json
    if ($manifest.path -cne $exe -or $manifest.name -cne 'se.upplasning.markering') { throw 'Incorrect native host.' }
    if ((Get-FileHash -LiteralPath $exe).Hash -ne (Get-FileHash -LiteralPath "$repo/build/bin/ReadSelection.exe").Hash) {
        throw 'Installed host does not match the build.'
    }
    foreach ($asset in Get-ChildItem -LiteralPath "$repo/browser/extension" -File) {
        $copy = Join-Path $extension $asset.Name
        if ((Get-FileHash -LiteralPath $copy).Hash -ne (Get-FileHash -LiteralPath $asset.FullName).Hash) {
            throw "Incorrect extension file $($asset.Name)."
        }
    }
    if ((Get-Content -LiteralPath "$extension/custom.txt") -cne 'Old version') { throw 'Unrelated file changed.' }
    if ((Get-ChildItem -LiteralPath $root -File -Force).Count -ne 2) { throw 'Backup files left after update.' }
} finally {
    if ((Resolve-Path -LiteralPath $case).Path -ne $case -or !(Split-Path $case -Leaf).StartsWith('cue-')) {
        throw 'Unexpected test directory.'
    }
    Remove-Item -LiteralPath $case -Recurse -Force
}
