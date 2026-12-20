#requires -Version 7.0
param([string]$CompilerPath='ISCC.exe')
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path $PSScriptRoot)
try {
    & $CompilerPath /Q tests/upgrade.iss
    if ($LASTEXITCODE) {throw 'Failed to build upgrade checks'}
    $log = Join-Path (Resolve-Path build) 'upgrade-test.log'
    $p = Start-Process -FilePath (Resolve-Path build/UpgradeTest.exe).Path -Wait -WindowStyle Hidden -PassThru -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',('/LOG="'+$log+'"'))
    if ($p.ExitCode) {
        Get-Content -LiteralPath $log -Tail 15
        throw 'Upgrade checks failed'
    }
    Write-Output 'Upgrade checks passed.'
} finally {
    Pop-Location
}
