#requires -Version 7.0
[CmdletBinding(SupportsShouldProcess)]
param()
$ErrorActionPreference = 'Stop'
$apply = $PSCmdlet.ShouldProcess($env:LOCALAPPDATA, 'Install Read on Cue extension files and register the host in Chrome and Edge')
$extension = & "$PSScriptRoot/stage.ps1" -Local $env:LOCALAPPDATA -Preview:(-not $apply)
if (!$apply) { return $extension }
$root = Split-Path -LiteralPath $extension
$hostfile=Join-Path $root 'native-host.json'
foreach($browser in 'Google\Chrome','Microsoft\Edge'){
    $key=[Microsoft.Win32.Registry]::CurrentUser.CreateSubKey("Software\$browser\NativeMessagingHosts\se.upplasning.markering")
    try {$key.SetValue('',$hostfile); if($key.GetValue('') -ne $hostfile){throw 'Host registration failed'}} finally {$key.Close()}
}
Write-Output $extension
