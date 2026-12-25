#requires -Version 7.0
param(
    [Parameter(Mandatory)][string]$Path,
    [Parameter(Mandatory)][string]$Version,
    [Parameter(Mandatory)][string]$Publisher
)
$ErrorActionPreference = 'Stop'
$file = Get-Item -LiteralPath $Path
if ($file.Name -cne 'ReadOnCue-Setup.exe' -or
    ([string]$file.VersionInfo.ProductName).Trim() -cne 'Read on Cue' -or
    ([string]$file.VersionInfo.ProductVersion).Trim() -cne $Version) {
    throw 'Unexpected installer name, product or version.'
}

. (Join-Path $PSScriptRoot 'signature-policy.ps1')
$signature = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $file.FullName
Get-VerifiedInstallerChecksum -File $file -Signature $signature -Publisher $Publisher
