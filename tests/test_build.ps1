#requires -Version 7.0
using namespace System.Management.Automation.Language
param([ValidateNotNullOrEmpty()][string]$CompilerPath)

# Measure only executable statements in the build and policy scripts under test.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$probes = @{}
$sources = @('build.ps1', 'installer/signature-policy.ps1', 'browser/install.ps1',
             'browser/stage.ps1', 'browser/extension-path.ps1')
if ($CompilerPath) { $sources += 'installer/verify-signature.ps1' }
try {
    foreach ($name in $sources) {
        $path = Join-Path $root $name
        $ast = (Get-Command -Name $path).ScriptBlock.Ast
        $commands = $ast.FindAll({ param($node) $node -is [CommandBaseAst] }, $true)
        $lines = $commands.Extent.StartLineNumber | Sort-Object -Unique
        $probes[$name] = Set-PSBreakpoint -Script $path -Line $lines -Action { continue }
    }

    if ($CompilerPath) {
        & "$root/build.ps1" -Installer -CompilerPath $CompilerPath
        & "$PSScriptRoot/test_upgrade.ps1" -CompilerPath $CompilerPath
        & "$PSScriptRoot/test_signing.ps1"
    } else {
        & "$root/build.ps1" -TestsOnly
        & "$PSScriptRoot/test_signature_policy.ps1"
    }
    & "$PSScriptRoot/test_browser_install.ps1"

    $report = [xml]'<coverage version="1"/>'
    foreach ($name in $probes.Keys) {
        $file = $report.CreateElement('file')
        $file.SetAttribute('path', $name)
        foreach ($probe in $probes[$name]) {
            $line = $report.CreateElement('lineToCover')
            $line.SetAttribute('lineNumber', [string]$probe.Line)
            $line.SetAttribute('covered', [Xml.XmlConvert]::ToString($probe.HitCount -gt 0))
            $null = $file.AppendChild($line)
        }
        $null = $report.DocumentElement.AppendChild($file)
    }
    $report.Save((Join-Path $root 'build/powershell-coverage.xml'))
} finally {
    foreach ($points in $probes.Values) { Remove-PSBreakpoint -Breakpoint $points }
}
