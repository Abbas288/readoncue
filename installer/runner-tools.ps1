#requires -Version 7.0
param([switch]$FFmpegOnly)
# Prepare an isolated compiler and a test-only FFmpeg for the hosted Windows runner.
$ErrorActionPreference = 'Stop'
$tools = Join-Path $env:RUNNER_TEMP 'reader-tools'
New-Item -ItemType Directory -Force -Path $tools | Out-Null

function Get-ReaderTool([string]$Name, [string]$Url, [string]$Digest) {
    $file = Join-Path $tools $Name
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) {
        Invoke-WebRequest -Uri $Url -OutFile $file
    }
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $Digest) {
        throw "Unexpected SHA-256 for $Name"
    }
    return $file
}

$zip = Get-ReaderTool 'ffmpeg.zip' 'https://files.pythonhosted.org/packages/d9/07/73b19acba7237928a8199c5526d9370b842bf51db457c4cbe835d7d2b9cd/imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl' 'c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7'
$ffmpeg = Join-Path $tools 'ffmpeg.exe'
$archive = [IO.Compression.ZipFile]::OpenRead($zip)
try {
    $binary = $archive.GetEntry('imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe')
    [IO.Compression.ZipFileExtensions]::ExtractToFile($binary, $ffmpeg, $true)
} finally { $archive.Dispose() }
$env:PATH = "$tools;$env:PATH"
if ($FFmpegOnly) { return }

$inno = Get-ReaderTool 'inno.exe' 'https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe' 'a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c'
if ((Get-AuthenticodeSignature -LiteralPath $inno).Status -ne 'Valid') { throw 'Invalid compiler signature' }
$dir = Join-Path $tools 'inno'
$setup = Start-Process -FilePath $inno -ArgumentList @('/CURRENTUSER','/PORTABLE=1','/VERYSILENT',
    '/NORESTART','/NOICONS','/SUPPRESSMSGBOXES',('/DIR="'+$dir+'"')) -WindowStyle Hidden -Wait -PassThru
if ($setup.ExitCode) { throw 'Inno Setup compiler installation failed' }
return (Resolve-Path -LiteralPath "$dir\ISCC.exe").Path
