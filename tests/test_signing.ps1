#requires -Version 7.0
# Run after build.ps1 -Installer. Only synthetic signatures can exercise the success
# path before the project has a signing certificate.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$verify = Join-Path $root 'installer/verify-signature.ps1'
$asset = 'ReadOnCue-Setup.exe'
$installer = Join-Path $root "dist/$asset"
$product = 'Read on Cue'
$config = [xml](Get-Content -Raw -LiteralPath (Join-Path $root 'installer/signpath.xml'))
$rule = $config.'artifact-configuration'.'zip-file'.'pe-file'
if ($rule.path -cne $asset -or $rule.'product-name' -cne $product -or
    $rule.'product-version' -cne '${version}') {
    throw 'Signing rule does not match the release artifact.'
}
$player = (Get-Item -LiteralPath (Join-Path $root 'dist/ReadOnCue.exe')).VersionInfo
$version = (Get-Item -LiteralPath $installer).VersionInfo.ProductVersion.Trim()
if ($player.ProductName -cne $product -or $player.OriginalFilename -cne 'ReadOnCue.exe' -or
    $player.ProductVersion -cne $version) {
    throw 'Player identity does not match the installer.'
}
$expected = (Get-FileHash -LiteralPath $installer).Hash.ToLowerInvariant() + "  $asset"

function Assert-ReaderRejection([string]$reason, [scriptblock]$check) {
    $message = ''
    try { $null = & $check } catch { $message = $_.Exception.Message }
    if (!$message.StartsWith($reason, [StringComparison]::Ordinal)) {
        throw "Expected $reason, got '$message'."
    }
}

$publisher = 'Test Publisher'
$invalidSignature = 'Invalid Authenticode signature ('
$signer = [pscustomobject]@{Name=$publisher}
$signer | Add-Member -MemberType ScriptMethod -Name GetNameInfo -Value { $this.Name }
$signature = [pscustomobject]@{
    Path=$installer
    Status='Valid'
    SignatureType='Authenticode'
    SignerCertificate=$signer
    TimeStamperCertificate=[object]::new()
}

# A synthetic signature must never change how the release script sees the unsigned build.
Assert-ReaderRejection $invalidSignature {
    & $verify -Path $installer -Version $version -Publisher $publisher
}
Assert-ReaderRejection 'Unexpected installer name, product or version.' {
    & $verify -Path $installer -Version '0.0.0' -Publisher $publisher
}

. (Join-Path $root 'installer/signature-policy.ps1')
$check = {
    Get-VerifiedInstallerChecksum -File $installer -Signature $signature -Publisher $publisher
}
if ((& $check) -cne $expected) { throw 'Wrong signed checksum' }
$signature.Path = 'another.exe'
Assert-ReaderRejection 'Wrong signature target.' $check
$signature.Path = $installer
$signature.Status = 'HashMismatch'
Assert-ReaderRejection $invalidSignature $check
$signature.Status = 'Valid'
$signature.SignatureType = 'Catalog'
Assert-ReaderRejection $invalidSignature $check
$signature.SignatureType = 'Authenticode'
$signer.Name = 'Another Publisher'
Assert-ReaderRejection 'Unexpected publisher' $check
$signer.Name = $publisher
$signature.TimeStamperCertificate = $null
Assert-ReaderRejection 'Missing signature timestamp.' $check
Write-Output 'Signing checks passed.'
