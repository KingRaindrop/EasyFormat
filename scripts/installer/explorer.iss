// Match format_core/explorer_menu.py. Never change a default file association.
const
#ifdef TestBuild
  ExplorerRoot = 'Software\EasyFormat.InstallTest.44875B8A\SystemFileAssociations';
#else
  ExplorerRoot = 'Software\Classes\SystemFileAssociations';
#endif
  ExplorerVerb = 'EasyFormat.Desktop.Open';
  ExplorerOwner = 'EasyFormat.Desktop.Managed';
  ExplorerExtensions =
    '3g2,3gp,aac,ac3,aif,aifc,aiff,amr,ape,asf,au,avi,bmp,caf,csv,dib,doc,docx,dts,eac3,' +
    'flac,flv,gif,heic,heif,hif,jfif,jpeg,jpg,m2ts,m4a,m4b,m4p,m4v,mka,mkv,mov,mp2,mp3,' +
    'mp4,mpeg,mpg,mts,mxf,odt,oga,ogg,ogv,opus,pdf,png,ra,rm,rmvb,rtf,tak,ts,tta,vob,' +
    'wav,webm,webp,wma,wmv,wv,xlsx';

function ExplorerKeys: TArrayOfString;
var
  I: Integer;
begin
  Result := StringSplit(ExplorerExtensions, [','], stExcludeEmpty);
  for I := 0 to GetArrayLength(Result) - 1 do
    Result[I] := ExplorerRoot + '\.' + Result[I] + '\shell\' + ExplorerVerb;
end;

function ExplorerProgram: String;
begin
  if IsUninstaller then
    Result := ExpandConstant('{app}\EasyFormat.exe')
  else
    Result := AddBackslash(WizardDirValue) + 'EasyFormat.exe';
end;

// The portable app uses the same marker. Check the quoted executable too.
// The app may have saved a custom --tools-dir argument before --open.
function IsInstalledVerb(const Key: String): Boolean;
var
  Marker: Cardinal;
  Command, Prefix: String;
begin
  Prefix := '"' + ExplorerProgram + '" ';
  Result := RegQueryDWordValue(HKCU, Key, ExplorerOwner, Marker) and (Marker = 1) and
    RegQueryStringValue(HKCU, Key + '\command', '', Command) and
    (CompareText(Copy(Command, 1, Length(Prefix)), Prefix) = 0);
end;

function HasInstalledMenu: Boolean;
var
  Keys: TArrayOfString;
  I: Integer;
begin
  Keys := ExplorerKeys;
  for I := 0 to GetArrayLength(Keys) - 1 do
    if IsInstalledVerb(Keys[I]) then begin
      Result := True;
      Exit;
    end;
  Result := False;
end;

procedure RemoveInstalledVerb(const Key: String);
var
  CommandKey: String;
begin
  if not IsInstalledVerb(Key) then Exit;
  CommandKey := Key + '\command';
  if not RegDeleteValue(HKCU, CommandKey, '') then begin
    Log('Failed to remove command from ' + CommandKey);
    Exit;
  end;
  RegDeleteKeyIfEmpty(HKCU, CommandKey);
  RegDeleteValue(HKCU, Key, 'MUIVerb');
  RegDeleteValue(HKCU, Key, 'MultiSelectModel');
  RegDeleteValue(HKCU, Key, ExplorerOwner);
  RegDeleteKeyIfEmpty(HKCU, Key);
  // Leave entries from other programs intact, including other file verbs.
  RegDeleteKeyIfEmpty(HKCU, ExtractFileDir(Key));
  RegDeleteKeyIfEmpty(HKCU, ExtractFileDir(ExtractFileDir(Key)));
end;

procedure RemoveExplorerMenu;
var
  Keys: TArrayOfString;
  I: Integer;
begin
  Keys := ExplorerKeys;
  for I := 0 to GetArrayLength(Keys) - 1 do
    RemoveInstalledVerb(Keys[I]);
#ifdef TestBuild
  RegDeleteKeyIfEmpty(HKCU, ExplorerRoot);
  RegDeleteKeyIfEmpty(HKCU, ExtractFileDir(ExplorerRoot));
#endif
end;

procedure ExplorerWarning(const MessageText: String);
begin
  Log(MessageText);
  SuppressibleMsgBox(MessageText, mbInformation, MB_OK, IDOK);
end;

function WriteInstalledVerb(const Key: String; var Created: Boolean): Boolean;
begin
  Result := False;
  Created := not RegKeyExists(HKCU, Key);
  if Created then begin
    if not RegWriteDWordValue(HKCU, Key, ExplorerOwner, 1) then Exit;
    if not RegWriteStringValue(HKCU, Key + '\command', '',
      '"' + ExplorerProgram + '" --open="%1"') then begin
      RegDeleteValue(HKCU, Key, ExplorerOwner);
      RegDeleteKeyIfEmpty(HKCU, Key + '\command');
      RegDeleteKeyIfEmpty(HKCU, Key);
      Exit;
    end;
  end else if not IsInstalledVerb(Key) then Exit;
  Result := RegWriteStringValue(HKCU, Key, 'MultiSelectModel', 'Single') and
            RegWriteStringValue(HKCU, Key, 'MUIVerb', CustomMessage('ExplorerLabel'));
end;

procedure ApplyExplorerMenu(Enabled: Boolean);
var
  Keys: TArrayOfString;
  Added: array of Boolean;
  I, J: Integer;
begin
  if not Enabled then begin
    RemoveExplorerMenu;
    Exit;
  end;
  if Pos('%', ExplorerProgram) > 0 then begin
    ExplorerWarning(CustomMessage('MenuPathIssue'));
    Exit;
  end;
  // Check every association before writing any of them.
  Keys := ExplorerKeys;
  for I := 0 to GetArrayLength(Keys) - 1 do
    if RegKeyExists(HKCU, Keys[I]) and not IsInstalledVerb(Keys[I]) then begin
      ExplorerWarning(CustomMessage('MenuInUse'));
      Exit;
    end;
  SetArrayLength(Added, GetArrayLength(Keys));
  for I := 0 to GetArrayLength(Keys) - 1 do
    if not WriteInstalledVerb(Keys[I], Added[I]) then begin
      for J := 0 to I do
        if Added[J] then RemoveInstalledVerb(Keys[J]);
      ExplorerWarning(CustomMessage('MenuFailed'));
      Exit;
    end;
end;
