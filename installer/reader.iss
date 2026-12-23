#define AppVersion GetStringFileInfo("..\dist\ReadOnCue.exe", "ProductVersion")
#define VoiceBase "https://huggingface.co/rhasspy/piper-voices/resolve/f91ed70ea42ea6cd64ed84e69e1d005dade0b9d7/"
#define HostKey "NativeMessagingHosts\se.upplasning.markering"

[Setup]
AppName=Read on Cue
AppPublisher=Abbas288
AppPublisherURL=https://github.com/Abbas288/readoncue
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
SetupIconFile=..\src\ReadOnCue.ico
UninstallDisplayIcon={app}\app\ReadOnCue.exe
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.22000
DefaultDirName={code:InstallRoot}
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableWelcomePage=yes
DisableFinishedPage=yes
AllowNoIcons=yes
WizardStyle=modern dynamic
Compression=lzma2/fast
SolidCompression=yes
ArchiveExtraction=full
ExtraDiskSpaceRequired=310000000
; Preserve setup identity and previous task choices across the rename.
SetupMutex=ClaudeReaderSetup
#ifdef SmokeTest
AppId=ReadOnCue.SmokeTest
CreateUninstallRegKey=no
CloseApplications=no
OutputDir=..\build
OutputBaseFilename=ReadOnCue-Test
#else
AppId=Abbas288.ClaudeReader
AppMutex=ClaudeLasUppGui
OutputDir=..\dist
OutputBaseFilename=ReadOnCue-Setup
#endif

[Messages]
WizardSelectTasks=Set up Read on Cue
SelectTasksDesc=Read selected text aloud with Ctrl+Alt+R.
SelectTasksLabel2=Setup downloads voices and audio tools (188 MB). Desktop text stays local. Optional Claude Code saves replies locally and sends text to Microsoft if local speech fails.
ButtonNext=&Install

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts"; Flags: unchecked
Name: "startup"; Description: "Start when I sign in"; Flags: unchecked
Name: "claude"; Description: "Claude Code - add a Stop hook and allow Microsoft fallback"; GroupDescription: "Optional integrations"; Flags: unchecked
Name: "browser"; Description: "Prepare the Edge and Chrome extension (requires Load unpacked)"; Flags: unchecked

[Files]
Source: "..\dist\ReadOnCue.exe"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "components.txt"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "..\build\notices.txt"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "..\build\edge_tts-7.4.2.tar.gz"; DestDir: "{app}\app"; Flags: ignoreversion
Source: "..\build\bin\TerminalBridge.exe"; DestDir: "{app}\app"; Tasks: claude; Flags: ignoreversion
Source: "..\dist\ReaderHook\*"; DestDir: "{app}\app\hook"; Tasks: claude; Flags: ignoreversion recursesubdirs
Source: "..\build\bin\ReadSelection.exe"; DestDir: "{app}\app\browser"; Tasks: browser; Flags: ignoreversion
Source: "..\browser\native-host.json"; DestDir: "{app}\app\browser"; Tasks: browser; Flags: ignoreversion
Source: "..\browser\extension\*"; DestDir: "{app}\app\browser\extension"; Tasks: browser; Flags: ignoreversion
Source: "{tmp}\piper\*"; DestDir: "{app}\piper-nst\piper"; Flags: external recursesubdirs ignoreversion
Source: "{tmp}\*.onnx*"; DestDir: "{app}\piper-nst"; Flags: external ignoreversion
Source: "{tmp}\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe"; DestDir: "{app}\tools"; DestName: "ffmpeg.exe"; Flags: external ignoreversion

#ifndef SmokeTest
[Icons]
Name: "{userprograms}\Read on Cue"; Filename: "{app}\app\ReadOnCue.exe"
Name: "{userdesktop}\Read on Cue"; Filename: "{app}\app\ReadOnCue.exe"; Tasks: desktopicon
Name: "{userstartup}\Read on Cue"; Filename: "{app}\app\ReadOnCue.exe"; Parameters: "--background"; Tasks: startup

[Run]
Filename: "{app}\app\ReadOnCue.exe"; Parameters: "--welcome"; Flags: nowait skipifsilent
Filename: "{app}\app\browser\extension"; Flags: shellexec nowait skipifsilent; Tasks: browser
#endif

[Code]
var
  Downloads: TDownloadWizardPage;
  PreviousIcon: String;

#include "upgrade.iss"

function InstallRoot(Param: String): String;
begin
  Result := PlayerRoot(ExpandConstant('{localappdata}'));
end;

procedure InitializeWizard;
begin
  Downloads := CreateDownloadPage('Setting up local speech',
    'Downloading and verifying the voices and audio tools.', nil);
  Downloads.ShowBaseNameInsteadOfUrl := True;
end;

procedure QueueFile(const Url, Name, Digest: String);
var
  Source, Target: String;
begin
  { Reuse a verified local copy on retries, upgrades or offline installs. }
  Target := ExpandConstant('{tmp}\') + Name;
  Source := ExpandConstant('{src}\ReaderFiles\') + Name;
  if not FileExists(Source) and (Pos('.onnx', Name) > 0) then
    Source := ExpandConstant('{app}\piper-nst\') + Name;
  if FileExists(Source) and FileCopy(Source, Target, False) then begin
    if CompareText(GetSHA256OfFile(Target), Digest) = 0 then Exit;
    DeleteFile(Target);
  end;
  Downloads.Add(Url, Name, Digest);
end;

procedure AddModel(const Folder, Name, ModelHash, ConfigHash: String);
begin
  QueueFile('{#VoiceBase}' + Folder + Name, Name, ModelHash);
  QueueFile('{#VoiceBase}' + Folder + Name + '.json', Name + '.json', ConfigHash);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Temp: String;
  NeedsRuntime: Boolean;
  ExitCode: Integer;
begin
  Result := '';
  Temp := ExpandConstant('{tmp}\');
  NeedsRuntime := not (FileExists(ExpandConstant('{sys}\msvcp140.dll')) and
    FileExists(ExpandConstant('{sys}\vcruntime140.dll')) and
    FileExists(ExpandConstant('{sys}\vcruntime140_1.dll')));
  Downloads.Clear;
  QueueFile('https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip',
    'Piper.zip', 'F3C58906402B24F3A96D92145F58ACBA6D86C9B5DB896D207F78DC80811EFCEA');
  AddModel('sv/sv_SE/nst/medium/', 'sv_SE-nst-medium.onnx',
    'DF011F56825A59DD1EFC080C38A65A1EF70407E60F63050E9246F43A3D7E471E',
    'D45DD74CBB4ECA58694BF04A97E243044092476F28A55AE26424F0653086980A');
  AddModel('en/en_US/lessac/medium/', 'en_US-lessac-medium.onnx',
    '5EFE09E69902187827AF646E1A6E9D269DEE769F9877D17B16B1B46EEAAF019F',
    'EFE19C417BED055F2D69908248C6BA650FA135BC868B0E6ABB3DA181DAB690A0');
  QueueFile('https://files.pythonhosted.org/packages/d9/07/73b19acba7237928a8199c5526d9370b842bf51db457c4cbe835d7d2b9cd/imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl',
    'FFmpeg.zip', 'C5D528E1DAA9C17C71D7A600C31E1A0983CA739A20DD014159B2B7431B0B1EA7');
  if NeedsRuntime then
    QueueFile('https://download.visualstudio.microsoft.com/download/pr/73aabf2e-9532-4f68-99f7-3247081a619c/CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B/VC_redist.x64.exe',
      'VC_redist.x64.exe', 'CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B');
  Downloads.Show;
  try
    try
      Downloads.Download;
      ExtractArchive(Temp + 'Piper.zip', Temp, '', True, nil);
      ExtractArchive(Temp + 'FFmpeg.zip', Temp, '', True, nil);
    except
      Result := 'Could not prepare ' + Downloads.LastBaseNameOrUrl + '. ' + GetExceptionMessage + #13#10 +
        'Check your connection and retry.';
      Exit;
    end;
  finally
    Downloads.Hide;
  end;
  if NeedsRuntime then begin
#ifdef SmokeTest
    Result := 'The smoke test requires the Microsoft Visual C++ x64 runtime.';
#else
    if not ShellExec('', Temp + 'VC_redist.x64.exe', '/install /passive /norestart', '',
        SW_SHOW, ewWaitUntilTerminated, ExitCode) or ((ExitCode <> 0) and (ExitCode <> 3010)) then
      Result := 'Allow the Microsoft Visual C++ x64 runtime to finish installing, then retry.';
    NeedsRestart := ExitCode = 3010;
#endif
  end;
end;

#ifdef SmokeTest
procedure CheckTestProfile;
begin
  if (CompareText(ExpandConstant('{app}'), GetEnv('USERPROFILE') + '\Local\Claude Reader') <> 0) and
     (CompareText(ExpandConstant('{app}'), GetEnv('USERPROFILE') + '\Local\Read on Cue') <> 0) then
    RaiseException('The test installation must use its synthetic profile.');
end;
#endif

procedure ConfigureClaude(Enable: Boolean);
var
  Hook, Mode, Action: String;
  ExitCode: Integer;
begin
  Hook := ExpandConstant('{app}\app\hook\ReaderHook.exe');
  if not FileExists(Hook) then Exit;
  if Enable then begin
    Mode := '--connect';
    Action := 'add';
  end else begin
    Mode := '--disconnect';
    Action := 'remove';
  end;
  if not Exec(Hook, Mode, '', SW_HIDE, ewWaitUntilTerminated, ExitCode) or (ExitCode <> 0) then
    SuppressibleMsgBox('Could not ' + Action + ' the ReaderHook.exe Stop hook. ' +
      'Check the JSON and permissions in .claude\settings.json.', mbError, MB_OK, IDOK)
  else if not Enable and not IsUninstaller then
    DeleteFile(ExpandConstant('{app}\app\TerminalBridge.exe'));
end;

#ifndef SmokeTest
procedure BrowserHost(const Browser: String; Enable: Boolean);
var
  Key, Host, Current, Desired: String;
begin
  Key := 'Software\' + Browser + '\{#HostKey}';
  Host := ExpandConstant('{app}\app\browser\native-host.json');
  Current := '';
  if RegValueExists(HKCU, Key, '') and not RegQueryStringValue(HKCU, Key, '', Current) then Exit;
  Desired := BrowserHostAfterSetup(Current, Host, ExpandConstant('{localappdata}'), Enable);
  if CompareText(Desired, Current) = 0 then Exit;
  if Desired = '' then begin
    RegDeleteValue(HKCU, Key, '');
    RegDeleteKeyIfEmpty(HKCU, Key);
  end else if not RegWriteStringValue(HKCU, Key, '', Desired) then
    SuppressibleMsgBox('Could not register the browser host for ' + Browser + '.',
      mbError, MB_OK, IDOK);
end;

procedure RemoveOwnedShortcut(const Link, Target: String);
var
  Shell, Shortcut: Variant;
begin
  if not FileExists(Link) then Exit;
  try
    Shell := CreateOleObject('WScript.Shell');
    Shortcut := Shell.CreateShortcut(Link);
    if CompareText(Shortcut.TargetPath, Target) = 0 then
      DeleteFile(Link);
  except
    Log('Could not verify an existing shortcut. Keeping it.');
  end;
end;
#endif

procedure CurStepChanged(CurStep: TSetupStep);
var
  Player: String;
begin
  if CurStep = ssInstall then begin
    { Remember the previous registration before Setup replaces it. }
#ifdef SmokeTest
    CheckTestProfile;
    PreviousIcon := ExpandConstant('{param:PreviousIcon|}');
#else
    RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\Abbas288.ClaudeReader_is1',
      'DisplayIcon', PreviousIcon);
#endif
  end;
  if CurStep <> ssPostInstall then Exit;
  ConfigureClaude(WizardIsTaskSelected('claude'));
  Player := ExpandConstant('{app}\app\ReadOnCue.exe');
  if FileExists(Player) and (CompareText(PreviousIcon, ExpandConstant('{app}\app\Claude-reader.exe')) = 0) then begin
#ifndef SmokeTest
    RemoveOwnedShortcut(ExpandConstant('{userprograms}\Claude Reader.lnk'), PreviousIcon);
    RemoveOwnedShortcut(ExpandConstant('{userstartup}\Claude Reader.lnk'), PreviousIcon);
    RemoveOwnedShortcut(ExpandConstant('{userdesktop}\Claude Reader.lnk'), PreviousIcon);
#endif
    DeleteFile(PreviousIcon);
  end;
#ifndef SmokeTest
  if not WizardIsTaskSelected('startup') then
    RemoveOwnedShortcut(ExpandConstant('{userstartup}\Read on Cue.lnk'), Player);
  if not WizardIsTaskSelected('desktopicon') then
    RemoveOwnedShortcut(ExpandConstant('{userdesktop}\Read on Cue.lnk'), Player);
  BrowserHost('Google\Chrome', WizardIsTaskSelected('browser'));
  BrowserHost('Microsoft\Edge', WizardIsTaskSelected('browser'));
  if WizardIsTaskSelected('browser') then
    SuppressibleMsgBox('Open edge://extensions or chrome://extensions. Turn on Developer mode, ' +
      'click Load unpacked and select the extension folder that opens next.', mbInformation, MB_OK, IDOK);
#endif
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep <> usUninstall then Exit;
#ifdef SmokeTest
  CheckTestProfile;
#endif
  ConfigureClaude(False);
#ifndef SmokeTest
  BrowserHost('Google\Chrome', False);
  BrowserHost('Microsoft\Edge', False);
#endif
end;
