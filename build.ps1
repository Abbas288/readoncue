#requires -Version 7.0
param([switch]$TestsOnly, [switch]$Installer, [string]$CompilerPath = 'ISCC.exe')
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $framework = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319'
    $compiler = Join-Path $framework 'csc.exe'
    $wpf = Join-Path $framework 'WPF'
    $common = @('/nologo', '/target:exe', '/optimize+', '/codepage:65001', '/reference:System.Web.Extensions.dll')
    New-Item -ItemType Directory -Force -Path 'build/bin' | Out-Null
    $automation = @("/reference:$wpf/UIAutomationClient.dll", "/reference:$wpf/UIAutomationTypes.dll", "/reference:$wpf/WindowsBase.dll")
    & $compiler @common @automation /reference:System.Management.dll /out:build\bin\TerminalBridge.exe src\windows\TerminalBridge.cs
    if ($LASTEXITCODE) { throw 'Terminal bridge build failed.' }
    & $compiler @common @automation /out:build\bin\SelectionBridge.exe src\windows\SelectionBridge.cs
    if ($LASTEXITCODE) { throw 'Selection bridge build failed.' }
    & $compiler @common /out:build\bin\ReadSelection.exe browser\ReadSelection.cs
    if ($LASTEXITCODE) { throw 'Browser host build failed.' }
    if ($TestsOnly) { return }
    # PyInstaller resolves resources relative to its generated spec files.
    $bundle = @('--noconfirm', '--specpath', 'build/spec', '--icon', "$PSScriptRoot/src/ReadOnCue.ico",
                '--add-data', "$PSScriptRoot/src/speech_sv.json:.", '--add-data', "$PSScriptRoot/src/speech_en.json:.")
    python -m PyInstaller @bundle --onefile --windowed --name ReadOnCue --add-binary "$PSScriptRoot/build/bin/SelectionBridge.exe:." --add-data "$PSScriptRoot/src/ReadOnCue.ico:." --collect-data edge_tts --version-file "$PSScriptRoot/installer/version.txt" src/reader_widget.pyw
    if ($LASTEXITCODE) { throw 'Application build failed.' }
    Get-Item dist/ReadOnCue.exe
    if ($Installer) {
        python -B installer/notices.py
        if ($LASTEXITCODE) { throw 'Could not collect third-party notices.' }
        # A folder build avoids extracting a Python runtime on every Claude response.
        python -m PyInstaller @bundle --onedir --console --name ReaderHook --exclude-module edge_tts --exclude-module aiohttp src/hook_entry.py
        if ($LASTEXITCODE) { throw 'Stop hook build failed.' }
        & $CompilerPath /Q installer/reader.iss
        if ($LASTEXITCODE) { throw 'Setup build failed.' }
        Get-Item dist/ReadOnCue-Setup.exe
    }
} finally {
    Pop-Location
}
