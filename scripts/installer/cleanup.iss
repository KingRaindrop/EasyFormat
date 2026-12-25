// Remove only known desktop state. Source files, outputs and resume-index
// records are never candidates for this cleanup.
#ifndef FileOnly
const
#ifdef TestBuild
  Prefs = 'Software\EasyFormat.UninstallTest.44875B8A\EasyFormat';
#else
  Prefs = 'Software\EasyFormat\EasyFormat';
#endif
#endif

function DesktopHexName(const Value: String; Count: Integer): Boolean;
var
  I: Integer;
begin
  Result := False;
  if Length(Value) <> Count then Exit;
  for I := 1 to Count do
    if Pos(Copy(Value, I, 1), '0123456789abcdef') = 0 then Exit;
  Result := True;
end;

function DesktopLockName(const Name: String): Boolean;
begin
  Result := (Length(Name) = 37) and (Copy(Name, 1, 8) = 'desktop-') and
            DesktopHexName(Copy(Name, 9, 24), 24) and (Copy(Name, 33, 5) = '.lock');
end;

procedure DeleteDesktopFile(const Path: String);
begin
  if not LocalPlainPath(Path) then Exit;
  if (ToolAttributes('\\?\' + Path) and $10) = 0 then
    if not DeleteFile('\\?\' + Path) then Log('Could not remove desktop state file ' + Path);
end;

procedure CleanDesktopFolder(const Folder: String; IsIPC: Boolean);
var
  Entry: TFindRec;
  Managed: Boolean;
begin
  if not LocalPlainPath(Folder) then Exit;
  if not DirExists(Folder) then Exit;
  if FindFirst(Folder + '\*', Entry) then
    try
      repeat
        if IsIPC then Managed := DesktopLockName(Entry.Name)
        else Managed := DesktopHexName(Lowercase(Entry.Name), 64);
        // Skip directories and reparse points, even with an expected name.
        if Managed and ((Entry.Attributes and $410) = 0) then
          DeleteDesktopFile(Folder + '\' + Entry.Name);
      until not FindNext(Entry);
    finally
      FindClose(Entry);
    end;
  if LocalPlainPath(Folder) then RemoveDir(Folder);
end;

procedure CleanDesktopRoot(const Root: String);
var
  Cache: String;
begin
  if not LocalPlainPath(Root) then Exit;
  if not DirExists(Root) then Exit;
  DeleteDesktopFile(Root + '\recovery.ini');
  DeleteDesktopFile(Root + '\recovery.ini.lock');
  // These two files are local queue state. Never follow any paths stored in them.
  DeleteDesktopFile(Root + '\queue-v1.json');
  DeleteDesktopFile(Root + '\queue-v1.results');
  CleanDesktopFolder(Root + '\ipc', True);
  Cache := Root + '\cache';
  if LocalPlainPath(Cache) then begin
    CleanDesktopFolder(Cache + '\qtpipelinecache-x86_64-little_endian-llp64', False);
    if LocalPlainPath(Cache) then RemoveDir(Cache);
  end;
  if LocalPlainPath(Root) then RemoveDir(Root);
end;

procedure CleanDesktopData;
#ifndef TestBuild
var
  Profile: String;
#endif
begin
#ifdef TestBuild
  CleanDesktopRoot(ExpandConstant('{app}\uninstall-test-data'));
#else
  CleanDesktopRoot(ExpandConstant('{localappdata}\EasyFormat'));
  // CSIDL_PROFILE resolves the account's profile without creating a folder.
  Profile := GetShellFolderByCSIDL($0028, False);
  if Profile <> '' then
    CleanDesktopRoot(AddBackslash(Profile) + 'AppData\LocalLow\EasyFormat');
#endif
#ifndef FileOnly
  RegDeleteValue(HKCU, Prefs + '\appearance', 'language');
  RegDeleteValue(HKCU, Prefs + '\appearance', 'accent');
  RegDeleteValue(HKCU, Prefs + '\appearance', 'theme');
  RegDeleteValue(HKCU, Prefs + '\appearance', 'switchMotion');
  RegDeleteValue(HKCU, Prefs + '\conversion', 'resourcesV1');
  RegDeleteKeyIfEmpty(HKCU, Prefs + '\appearance');
  RegDeleteKeyIfEmpty(HKCU, Prefs + '\conversion');
  RegDeleteKeyIfEmpty(HKCU, Prefs);
  RegDeleteKeyIfEmpty(HKCU, ExtractFileDir(Prefs));
#endif
end;
