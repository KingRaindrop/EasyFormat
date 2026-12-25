// Only inspect local paths. Never launch a program from PATH during setup.
function ToolDriveType(Root: String): Cardinal;
  external 'GetDriveTypeW@kernel32.dll stdcall';
function ToolAttributes(Name: String): Cardinal;
  external 'GetFileAttributesW@kernel32.dll stdcall';

function LocalPlainPath(const Value: String): Boolean;
var
  Path, Parent: String;
  Attr: Cardinal;
begin
  Result := False;
  if (Length(Value) < 3) or (Copy(Value, 2, 2) <> ':\') or
     (Pos('\..\', Value + '\') <> 0) or (Pos(':', Copy(Value, 3, Length(Value))) <> 0) then Exit;
  case ToolDriveType(Copy(Value, 1, 3)) of
    2, 3, 5, 6: Path := RemoveBackslashUnlessRoot(Value);
  else
    Exit;
  end;
  while Length(Path) > 3 do begin
    // The raw Win32 API needs an extended local path beyond MAX_PATH.
    Attr := ToolAttributes('\\?\' + Path);
    if (Attr = $FFFFFFFF) or ((Attr and $400) <> 0) then Exit;
    Parent := ExtractFileDir(Path);
    if Length(Parent) >= Length(Path) then Exit;
    Path := Parent;
  end;
  Result := True;
end;

#ifndef ExternalToolsOnly
function HasToolPair(const Folder: String): Boolean;
var
  Bin: String;
begin
  Bin := AddBackslash(Folder);
  Result := LocalPlainPath(Folder) and
    LocalPlainPath(Bin + 'ffmpeg.exe') and LocalPlainPath(Bin + 'ffprobe.exe') and
    FileExists(Bin + 'ffmpeg.exe') and FileExists(Bin + 'ffprobe.exe');
end;

function FindSystemTools: String;
var
  Entries: TArrayOfString;
  I: Integer;
  Folder: String;
begin
  Result := '';
  // An explicit environment setting also takes precedence in the workbench.
  Folder := GetEnv('FORMAT_FACTORY_FFMPEG_DIR');
  if Folder <> '' then begin
    if HasToolPair(Folder) then Result := Folder;
    Exit;
  end;
  Entries := StringSplit(GetEnv('PATH'), [';'], stExcludeEmpty);
  for I := 0 to GetArrayLength(Entries) - 1 do begin
    Folder := RemoveBackslashUnlessRoot(RemoveQuotes(Entries[I]));
    if (Folder <> '') and (CompareText(Folder, GetCurrentDir) <> 0) and HasToolPair(Folder) then begin
      Result := Folder;
      Exit;
    end;
  end;
end;

function PreviousTools: Boolean;
var
  Base: String;
begin
  Base := AddBackslash(PreviousDir) + 'engines\ffmpeg\';
  Result := FileExists(Base + 'bin\ffmpeg.exe') or FileExists(Base + 'bin\ffprobe.exe') or
    FileExists(Base + 'LICENSE');
end;

// The resume key includes the engine's file identity and creation time.
// Keep an unchanged engine in place, preserving the original uninstall log.
function EngineNeedsInstall(const Name, Digest: String): Boolean;
var
  Path: String;
begin
  Result := True;
  if not IsUpgrade then Exit;
  Path := ExpandConstant('{app}\engines\ffmpeg\bin\') + Name;
  if not LocalPlainPath(Path) or not FileExists(Path) then Exit;
  try
    Result := CompareText(GetSHA256OfFile(Path), Digest) <> 0;
  except
    Log('Could not verify installed engine. Reinstalling ' + Name);
  end;
end;

// Retire only known bundled files after a successful opt-out upgrade. Never
// remove entire folders or touch the external tool directory.
procedure RetireTool(const FileName, Digest: String);
begin
  if not LocalPlainPath(FileName) or not FileExists(FileName) then Exit;
  try
    if CompareText(GetSHA256OfFile(FileName), Digest) = 0 then begin
      if not DeleteFile(FileName) then Log('Could not remove bundled file ' + FileName);
    end else
      Log('Preserving an unrecognized tool file ' + FileName);
  except
    Log('Could not verify bundled file ' + FileName);
  end;
end;

procedure RetireBundledTools;
var
  Base: String;
begin
  Base := ExpandConstant('{app}\engines\ffmpeg');
  if not LocalPlainPath(Base) then Exit;
  RetireTool(Base + '\bin\ffmpeg.exe', '{#FfmpegDigest}');
  RetireTool(Base + '\bin\ffprobe.exe', '{#FfprobeDigest}');
  RetireTool(Base + '\LICENSE', '{#LicenseDigest}');
  RetireTool(Base + '\README.txt', '{#ReadmeDigest}');
  if LocalPlainPath(Base + '\bin') then RemoveDir(Base + '\bin');
  RemoveDir(Base);
  RemoveDir(ExtractFileDir(Base));
end;
#endif
