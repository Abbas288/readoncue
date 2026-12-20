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
