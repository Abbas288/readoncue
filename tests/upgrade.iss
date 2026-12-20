; Run the installer's path decisions in a temporary directory, without registration.
[Setup]
AppName=Read on Cue upgrade tests
AppVersion=1
CreateAppDir=no
Uninstallable=no
PrivilegesRequired=lowest
OutputDir=..\build
OutputBaseFilename=UpgradeTest

[Code]
#include "..\installer\upgrade.iss"

procedure Expect(const Actual, Expected: String);
begin
  if Actual <> Expected then
    RaiseException('Expected ' + Expected + ', got ' + Actual);
end;

procedure CurStepChanged(Step: TSetupStep);
var
  Local, Old, Previous, Active, OldExe, ActiveExe: String;
begin
  if Step <> ssInstall then Exit;
  Local := ExpandConstant('{tmp}\Local');
  Old := Local + '\Claude-uppl' + #228 + 'sning';
  Previous := Local + '\Claude Reader';
  Active := Local + '\Read on Cue';
  Expect(PlayerRoot(Local), Active);
  ForceDirectories(Previous + '\app');
  Expect(PlayerRoot(Local), Previous);
  ForceDirectories(Old + '\app');
  Expect(PlayerRoot(Local), Old);
  OldExe := Previous + '\app\Claude-reader.exe';
  SaveStringToFile(OldExe, 'test', False);
  Expect(PlayerRoot(Local), Previous);
  ForceDirectories(Active + '\app');
  ActiveExe := Active + '\app\ReadOnCue.exe';
  SaveStringToFile(ActiveExe, 'test', False);
  Expect(PlayerRoot(Local), Active);
  DeleteFile(ActiveExe);
  SaveStringToFile(Previous + '\app\ReadOnCue.exe', 'test', False);
  Expect(PlayerRoot(Local), Previous);
end;
