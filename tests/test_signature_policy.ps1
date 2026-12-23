#requires -Version 7.0
# Exercise the release policy without a certificate or a packaged build.
param([System.IO.FileInfo]$Fixture = (Get-Item -LiteralPath $PSCommandPath))
$ErrorActionPreference = 'Stop'
$expected = (Get-FileHash -LiteralPath $Fixture.FullName).Hash.ToLowerInvariant() + "  $($Fixture.Name)"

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
    Path=$Fixture.FullName
    Status='Valid'
    SignatureType='Authenticode'
    SignerCertificate=$signer
    TimeStamperCertificate=[object]::new()
}

. "$PSScriptRoot/../installer/signature-policy.ps1"
$check = {
    Get-VerifiedInstallerChecksum -File $Fixture.FullName -Signature $signature -Publisher $publisher
}
if ((& $check) -cne $expected) { throw 'Wrong signed checksum' }
$signature.Path = 'another.exe'
Assert-ReaderRejection 'Wrong signature target.' $check
$signature.Path = $Fixture.FullName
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
