# Build and test Read on Cue

For normal use, [download the installer](../README.md). These instructions are for contributors.

## Build on Windows

Tested with Windows 11 x64, Windows Terminal, PowerShell 7 and Python 3.13 with Tcl/Tk. The build uses the 64-bit .NET Framework 4.x C# compiler and WPF assemblies supplied with Windows. Install [FFmpeg](https://ffmpeg.org/download.html) and make sure `ffmpeg.exe` is on PATH.

Run these commands from the repository root in PowerShell 7.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
.\build.ps1
```

The build produces `dist\ReadOnCue.exe` and three helpers in `build\bin`. The player bundles Python and `SelectionBridge.exe`. A manual hook uses your Python installation.

## Create the Windows installer

Install [Inno Setup](https://jrsoftware.org/inno-setup/downloads) 6.7.4 and activate the virtual environment above. Run the following in PowerShell 7, substituting the path to your compiler if needed.

```powershell
$compiler = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
.\build.ps1 -Installer -CompilerPath $compiler
```

The output is `dist\ReadOnCue-Setup.exe`. The installer packages the player, optional standalone Stop hook, browser host and extension. The build collects license notices and downloads the matching edge-tts source archive. Setup fetches the external speech tools and models from the [pinned locations](../installer/reader.iss) with SHA-256 verification.

The local build is unsigned. Run `./tests/test_signing.ps1` after building to exercise the verification checks. See the [code signing policy](../SIGNING.md) for the manual GitHub workflow.

## Tests

The [Checks workflow](../.github/workflows/checks.yml) builds the Windows helpers on pull requests. Pushes to `main` also build an unsigned installer, check upgrades and verify that the release check rejects the unsigned file. Signing and release artifacts stay in the manual installer workflow.

Run the workflow checks locally with the development dependencies.

```powershell
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -B -m unittest discover -s tests -p test_quality.py
```

With the virtual environment activated, build the three helpers and run the test suite. Tests use synthetic text, mocked speech and hidden windows. The selection test uses an invisible WPF window and a private Windows message queue. It never registers global shortcuts. The pitch test uses FFmpeg to process a 440 Hz tone at all six speeds without playing it through the speakers.

```powershell
.\tests\test_build.ps1
python -B -m coverage run tests/run_hidden.py
python -m coverage xml
```

The build check tests browser updates in temporary profiles without registering a native host. It checks the signing policy with synthetic signatures. To include packaging and the real signature verifier, run `.\tests\test_build.ps1 -CompilerPath $compiler`. Only SonarQube-enabled pushes to `main` upload the Python and PowerShell coverage reports from `build/`.

For end-to-end testing, run the following after building the installer. The upgrade checks use temporary paths without changing Windows registration. Both installation runs use a fresh temporary profile in `build`, synthesize test sentences in both languages and uninstall. The test build disables user shortcuts, Windows registration and automatic launch. The integration run exercises the packaged hook against synthetic settings.

```powershell
.\tests\test_upgrade.ps1 -CompilerPath $compiler
.\tests\test_installer.ps1 -CompilerPath $compiler
.\tests\test_installer.ps1 -CompilerPath $compiler -WithIntegrations
```

## SonarQube Cloud (optional)

The Windows checks run without SonarQube credentials. To enable the separate scan, import only this repository in [SonarQube Cloud](https://sonarcloud.io/), choose CI-based analysis and disable automatic analysis. This lets the scanner use [sonar-project.properties](../sonar-project.properties), including the `.pyw` extension.

Enable [secretless analysis for GitHub Actions](https://docs.sonarsource.com/sonarqube-cloud/analyzing-source-code/ci-based-analysis/secretless-analysis) in the SonarQube organization's analysis settings. This applies to every linked project in that organization. In the GitHub repository's Actions settings, set the variable `SONAR_ENABLED` to `true`.

Only the scan job requests a short-lived token for the linked project, after the Windows checks pass on a push to `main`. Pull requests run Windows checks without this permission. Verify that `reader_widget.pyw` appears in the first analysis.

To read the results in Codex, merge [the read-only MCP settings](../tools/sonarqube.toml) into your user `~/.codex/config.toml`, then run `codex mcp login sonarqube --scopes mcp:tools:read`. Start a new Codex session and ask it to list SonarQube organizations and check the project's quality gate. This login uses your personal SonarQube permissions.

## Reusing verified downloads

For repeated tests or an offline installation, put the original files below in a `ReaderFiles` folder next to the setup executable. For smoke tests the folder is `build\ReaderFiles`. The URLs and required SHA-256 values are in [reader.iss](../installer/reader.iss). Setup downloads any missing or mismatched files.

- `Piper.zip` is the original Windows AMD64 archive.
- `FFmpeg.zip` is the original Windows AMD64 imageio-ffmpeg wheel renamed without unpacking it.
- Include `sv_SE-nst-medium.onnx`, `en_US-lessac-medium.onnx` and both matching `.onnx.json` files.
- Include `VC_redist.x64.exe` if the Microsoft Visual C++ x64 runtime is missing.

## Manual installation for development

The remainder applies only to a manual setup without the installer.

### Set up local speech

Download [Piper for Windows x64, release 2023.11.14-2](https://github.com/rhasspy/piper/releases/tag/2023.11.14-2). Download both the `.onnx` model and `.onnx.json` configuration for [Swedish NST medium](https://huggingface.co/rhasspy/piper-voices/tree/main/sv/sv_SE/nst/medium) and [US English Lessac medium](https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_US/lessac/medium). Keep the DLLs and language data from the Piper archive alongside the executable.

```text
%LOCALAPPDATA%\Read on Cue\piper-nst\
  piper\
    piper.exe
    espeak-ng-data\
    ...
  sv_SE-nst-medium.onnx
  sv_SE-nst-medium.onnx.json
  en_US-lessac-medium.onnx
  en_US-lessac-medium.onnx.json
```

### Install the player

For a fresh installation, copy the player, hook, speech rules and terminal bridge to your profile.

```powershell
$app = Join-Path $env:LOCALAPPDATA 'Read on Cue\app'
$hooks = Join-Path $env:USERPROFILE '.claude\hooks'
New-Item -ItemType Directory -Force -Path $app,$hooks | Out-Null
Copy-Item dist\ReadOnCue.exe -Destination $app
Copy-Item src\reader_hook.py,src\reader_paths.py,src\speech_sv.json,src\speech_en.json,src\terminal_tabs.py,build\bin\TerminalBridge.exe -Destination $hooks
Start-Process (Join-Path $app 'ReadOnCue.exe')
```

### Updating an existing installation

For an installer-managed upgrade, run Setup over the existing installation. Keep the original application ID and native messaging host ID so Windows and the browser recognize the upgrade.

For manual installations, close the player and back up the existing app and hook files. Keep the existing data folder under `%LOCALAPPDATA%`. Look for the folder containing `piper-nst`. Copy `ReadOnCue.exe` into its `app` subfolder and update desktop copies and shortcuts to point to the new executable. Update `reader_paths.py` beside the manual hook. If you use the extension, run `browser/install.ps1` again and reload it. Confirm the new player launches before retiring the old executable.

To run from source, build the helpers with `.\build.ps1 -TestsOnly`, then run `python src\reader_widget.pyw`. New checkouts store local preferences in `.state`. Existing checkouts keep their settings in place.

For versions before 1.5, also copy both updated speech rule files and `reader_hook.py` to the hooks directory. Previously cached audio uses the old timing. The player regenerates it once for sources with prefetch enabled.

For versions before 1.3, place both Lessac files beside your existing NST model. Old text files may already contain expanded Swedish abbreviations. New responses are formatted for speech when the player chooses a voice.

When upgrading from version 1.1 or earlier, copy the hook files listed above. Update the Stop hook and any stop shortcut to use `reader_hook.py`. Run the browser installer again and reload the extension in your browser.

The player imports older preferences and tab bindings without changing the original files. It reuses existing response, voice and cache directories. The browser installer preserves the original extension path and ID.

### Claude Code

Merge this Stop hook into your existing Claude Code hook configuration. Replace `C:/Users/YOU` with your profile path. Keep any existing hooks. The command uses the Windows Python launcher.

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "py -3.13 \"C:/Users/YOU/.claude/hooks/reader_hook.py\""
          }
        ]
      }
    ]
  }
}
```

Open an interactive Claude Code session in Windows Terminal and complete a prompt. Pick the tab in the widget and press play. The terminal bridge uses Windows UI Automation to track tab names and assign colors. See the [Claude Code hooks reference](https://code.claude.com/docs/en/hooks).

### Edge and Chrome

Use `.\browser\install.ps1 -WhatIf` to check the required files and see the destination without writing files or changing the registry.

1. Run `.\browser\install.ps1` in PowerShell 7. It copies the extension files and registers the Native Messaging host for the current Windows user in Edge and Chrome.
2. Open `edge://extensions` or `chrome://extensions`, enable developer mode and select **Load unpacked**.
3. Choose the directory printed by the installer, normally `%LOCALAPPDATA%\Read on Cue\browser\extension`. Select text on a webpage and right-click **Read selection**.

The public key in the extension manifest keeps its ID stable for the local host registration.

To add the optional global stop shortcut, assign **Ctrl+Alt+Q** to a Windows Start menu shortcut running `py -3.13 "C:/Users/YOU/.claude/hooks/reader_hook.py" --stop`.
