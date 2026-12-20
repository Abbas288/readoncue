function PlayerRoot(const Local: String): String;
var
  Folders: array[0..2] of String;
  I: Integer;
begin
  { Prefer an installed player over a directory left by a previous version. }
  Folders[0] := Local + '\Claude-uppl' + #228 + 'sning';
  Folders[1] := Local + '\Claude Reader';
  Folders[2] := Local + '\Read on Cue';
  for I := 0 to 2 do
    if FileExists(Folders[I] + '\app\ReadOnCue.exe') then begin
      Result := Folders[I];
      Exit;
    end;
  for I := 0 to 1 do
    if FileExists(Folders[I] + '\app\Claude-reader.exe') then begin
      Result := Folders[I];
      Exit;
    end;
  for I := 0 to 1 do
    if DirExists(Folders[I]) then begin
      Result := Folders[I];
      Exit;
    end;
  Result := Folders[2];
end;

function BrowserHostAfterSetup(const Current, Host, Local: String; Enable: Boolean): String;
begin
  Result := Current;
  { Older manual hosts start the retired executable when no player is running.
    Take over only known registrations when the user selects the integration. }
  if Enable and ((Current = '') or
     (CompareText(Current, Local + '\Claude Reader\browser\native-host.json') = 0) or
     (CompareText(Current, Local + '\Claude-uppl' + #228 + 'sning\webb\native-host.json') = 0)) then
    Result := Host
  else if not Enable and (CompareText(Current, Host) = 0) then Result := '';
end;
