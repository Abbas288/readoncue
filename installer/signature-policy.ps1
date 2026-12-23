function Get-VerifiedInstallerChecksum {
    param(
        [Parameter(Mandatory)][System.IO.FileInfo]$File,
        [Parameter(Mandatory)][object]$Signature,
        [Parameter(Mandatory)][string]$Publisher
    )
    if ($Signature.Path -ne $File.FullName) { throw 'Wrong signature target.' }
    if ($Signature.Status -ne 'Valid' -or $Signature.SignatureType -ne 'Authenticode') {
        throw "Invalid Authenticode signature ($($Signature.Status))."
    }
    $subject = $Signature.SignerCertificate.GetNameInfo('SimpleName', $false)
    if ($subject -cne $Publisher) { throw "Unexpected publisher '$subject'." }
    if (!$Signature.TimeStamperCertificate) { throw 'Missing signature timestamp.' }

    $hash = (Get-FileHash -LiteralPath $File.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $($File.Name)"
}
