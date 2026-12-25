; Windows x64 per-user installer. Compile through scripts/build-installer.ps1.
#ifndef BuildVersion
  #error Build through scripts/build-installer.ps1 to supply the release version
#endif
#ifdef TestBuild
  #ifdef FileOnly
    #define Product "EasyFormat File Test"
  #else
    #define Product "EasyFormat Install Test"
  #endif
  #define Identity "EasyFormat.InstallTest.44875B8A"
  #define SetupName "EasyFormat-Setup-Test"
#else
  #define Product "EasyFormat"
  #define Identity "EasyFormat.Desktop.Windows.x64"
  #define SetupName "EasyFormat-Setup"
#endif

[Setup]
AppId={#Identity}
AppName={#Product}
AppVersion={#BuildVersion}
AppVerName={#Product} {#BuildVersion}
AppPublisher=EasyFormat
#ifdef SignRelease
SignTool=EasyFormatPublisher
SignedUninstaller=yes
#endif
VersionInfoProductName={#Product}
VersionInfoVersion={#BuildVersion}.0
VersionInfoProductVersion={#BuildVersion}.0
VersionInfoDescription={#Product} Setup
SetupArchitecture=x64
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#Product}
UsePreviousAppDir=yes
DisableDirPage=no
DirExistsWarning=no
AllowUNCPath=no
AllowRootDirectory=no
DisableProgramGroupPage=yes
DisableWelcomePage=yes
DisableReadyPage=yes
UsePreviousTasks=yes
OutputDir={#Output}
OutputBaseFilename={#SetupName}
SetupIconFile=..\..\desktop_ui\assets\easyformat.ico
UninstallDisplayIcon={app}\EasyFormat.exe
UninstallDisplayName={#Product}
UninstallLogMode=append
SetupMutex={#Identity}.Setup
#ifndef TestBuild
AppMutex=Local\EasyFormat.Desktop.Windows.x64.Running
#endif
CloseApplications=no
RestartApplications=no
#ifdef FileOnly
CreateUninstallRegKey=no
#else
ChangesAssociations=yes
#endif
WizardStyle=modern light hidebevels
WizardSizePercent=115,132
WizardResizable=no
WizardImageFile={#Art}\sidebar.png
WizardSmallImageFile={#Art}\logo.png
WizardImageStretch=yes
WizardImageBackColor=#fff6d9
LanguageDetectionMethod=uilanguage
UsePreviousLanguage=no
ShowLanguageDialog=no
#ifdef TestBuild
Compression=none
#else
Compression=lzma2/max
LZMADictionarySize=131072
LZMANumBlockThreads=1
SolidCompression=yes
#endif

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "zhcn"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

#include "messages.iss"

[Tasks]
#ifndef ExternalToolsOnly
Name: "ffmpeg"; Description: "{cm:ToolsChoice}"
#endif
Name: "desktopicon"; Description: "{cm:DesktopShortcut}"
Name: "startmenuicon"; Description: "{cm:StartShortcut}"
Name: "explorermenu"; Description: "{cm:ExplorerTask}"; Flags: unchecked

[Files]
Source: "{#Art}\logo.png"; Flags: dontcopy
Source: "{#Art}\media.png"; Flags: dontcopy
Source: "{#Payload}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs sortfilesbyextension
Source: "{#Payload}\EasyFormat.exe"; DestDir: "{app}"; Flags: ignoreversion

#ifndef ExternalToolsOnly
; Keep the optional binaries last so a minimal install can skip the solid block.
Source: "{#Payload}\engines\ffmpeg\bin\ffmpeg.exe"; DestDir: "{app}\engines\ffmpeg\bin"; Check: BundledToolsSelected and EngineNeedsInstall('ffmpeg.exe', '{#FfmpegDigest}'); Flags: ignoreversion
Source: "{#Payload}\engines\ffmpeg\bin\ffprobe.exe"; DestDir: "{app}\engines\ffmpeg\bin"; Check: BundledToolsSelected and EngineNeedsInstall('ffprobe.exe', '{#FfprobeDigest}'); Flags: ignoreversion
Source: "{#Payload}\engines\ffmpeg\LICENSE"; DestDir: "{app}\engines\ffmpeg"; Check: BundledToolsSelected; Flags: ignoreversion
Source: "{#Payload}\engines\ffmpeg\README.txt"; DestDir: "{app}\engines\ffmpeg"; Check: BundledToolsSelected; Flags: ignoreversion
#endif

[Icons]
#ifdef TestBuild
; Interactive smoke tests must never touch the real desktop or Start menu.
Name: "{app}\Desktop-Test"; Filename: "{app}\EasyFormat.exe"; WorkingDir: "{app}"; Check: DesktopSelected
Name: "{app}\Start-Test"; Filename: "{app}\EasyFormat.exe"; WorkingDir: "{app}"; Check: StartSelected
#else
Name: "{userdesktop}\{#Product}"; Filename: "{app}\EasyFormat.exe"; WorkingDir: "{app}"; Check: DesktopSelected
Name: "{userprograms}\{#Product}"; Filename: "{app}\EasyFormat.exe"; WorkingDir: "{app}"; Check: StartSelected
#endif

#ifndef TestBuild
[Run]
Filename: "{app}\EasyFormat.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent unchecked
#endif

[Code]
#include "explorer.iss"

const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#Identity}_is1';
var
  PreviousDir, PreviousVersion, ActionName: String;
  IsUpgrade, Downgrade: Boolean;

#ifdef FileOnly
function TestState: String;
begin
  Result := ExpandConstant('{param:TESTSTATE|}');
end;
#endif

function InitializeSetup: Boolean;
var
  OldNumber, NewNumber: Int64;
begin
  Result := True;
#ifdef FileOnly
  if (ExtractFileName(TestState) <> 'install-test.ini') or (not FileExists(TestState)) then begin
    Result := False;
    Exit;
  end;
  PreviousDir := GetIniString('Install', 'InstallLocation', '', TestState);
  PreviousVersion := GetIniString('Install', 'DisplayVersion', '', TestState);
#else
  if not RegQueryStringValue(HKCU64, UninstallKey, 'InstallLocation', PreviousDir) then Exit;
  RegQueryStringValue(HKCU64, UninstallKey, 'DisplayVersion', PreviousVersion);
#endif
  PreviousDir := RemoveBackslashUnlessRoot(PreviousDir);
  IsUpgrade := PreviousDir <> '';
  if IsUpgrade and (PreviousVersion <> '') then
    if StrToVersion(PreviousVersion, OldNumber) and StrToVersion('{#BuildVersion}', NewNumber) then
      Downgrade := ComparePackedVersion(OldNumber, NewNumber) > 0;
  if Downgrade then begin
    SuppressibleMsgBox(CustomMessage('NewerVersion'), mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

function HasContents(const Folder: String): Boolean;
var
  F: TFindRec;
begin
  Result := False;
  if not DirExists(Folder) then Exit;
  if FindFirst(AddBackslash(Folder) + '*', F) then
    try
      repeat
        if (F.Name <> '.') and (F.Name <> '..') then begin
          Result := True;
          Exit;
        end;
      until not FindNext(F);
    finally
      FindClose(F);
    end;
end;

function DestinationIssue: String;
var
  Folder: String;
begin
  Result := '';
  Folder := RemoveBackslashUnlessRoot(ExpandFileName(WizardDirValue));
  if IsUpgrade then begin
    if CompareText(PreviousDir, Folder) <> 0 then
      Result := CustomMessage('SameFolder');
  end else if HasContents(Folder) then
    Result := CustomMessage('NonemptyFolder');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := DestinationIssue;
end;

#include "tools.iss"
#include "wizard.iss"
#include "cleanup.iss"

#ifndef ExternalToolsOnly
function BundledToolsSelected: Boolean;
begin
  // Inno can recalculate the skipped tasks page after NextButtonClick.
  // Always read the displayed checkbox on the interactive route.
  if WizardSilent or not Initialized then Result := WizardIsTaskSelected('ffmpeg')
  else Result := ToolsChoice.Checked;
end;
#endif

function DesktopSelected: Boolean;
begin
  if WizardSilent then Result := WizardIsTaskSelected('desktopicon')
  else Result := DesktopChoice.Checked;
end;

function StartSelected: Boolean;
begin
  if WizardSilent then Result := WizardIsTaskSelected('startmenuicon')
  else Result := StartChoice.Checked;
end;

#ifndef TestBuild
procedure RetireShortcut(const LinkPath: String);
var
  Shell, Shortcut: Variant;
begin
  if not IsUpgrade or not FileExists(LinkPath) then Exit;
  try
    Shell := CreateOleObject('WScript.Shell');
    Shortcut := Shell.CreateShortcut(LinkPath);
    if CompareText(Shortcut.TargetPath, ExpandConstant('{app}\EasyFormat.exe')) = 0 then
      DeleteFile(LinkPath);
  except
    Log('Could not verify shortcut. Preserving it.');
  end;
end;
#endif

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep <> ssPostInstall then Exit;
#ifndef ExternalToolsOnly
  if IsUpgrade and not BundledToolsSelected then RetireBundledTools;
#endif
#ifdef FileOnly
  SetIniString('Install', 'InstallLocation', ExpandConstant('{app}'), TestState);
  SetIniString('Install', 'DisplayVersion', '{#BuildVersion}', TestState);
#else
  if WizardSilent then ApplyExplorerMenu(WizardIsTaskSelected('explorermenu'))
  else ApplyExplorerMenu(MenuChoice.Checked);
#ifndef TestBuild
  if not DesktopSelected then RetireShortcut(ExpandConstant('{userdesktop}\{#Product}.lnk'));
  if not StartSelected then RetireShortcut(ExpandConstant('{userprograms}\{#Product}.lnk'));
#endif
#endif
end;

#ifndef TestBuild
function InitializeUninstall: Boolean;
begin
  Result := not CheckForMutexes('Local\EasyFormat.Desktop.Windows.x64.Running');
  if not Result then
    SuppressibleMsgBox(CustomMessage('CloseBeforeUninstall'), mbError, MB_OK, IDOK);
end;

// Verify ownership and hashes of checkpoints before removing the runtime.
procedure RetireCheckpoints;
var
  ProgramPath: String;
  Code: Integer;
begin
  ProgramPath := ExpandConstant('{app}\EasyFormat.exe');
  try
    if LocalPlainPath(ProgramPath) and
        (CompareText(GetSHA256OfFile(ProgramPath), '{#AppDigest}') = 0) then begin
      CreateMutex('Local\EasyFormat.Desktop.Windows.x64.Uninstall');
      if Exec(ProgramPath, '/clean-resume', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code)
         and (Code = 0) then Exit;
    end;
  except
    Log('Could not validate the checkpoint cleanup helper.');
  end;
  Log('Checkpoint cleanup incomplete.');
  SuppressibleMsgBox(CustomMessage('CheckpointsLeft'), mbInformation, MB_OK, IDOK);
end;
#endif

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
#ifndef TestBuild
  if CurUninstallStep = usUninstall then RetireCheckpoints;
#endif
  if CurUninstallStep <> usPostUninstall then Exit;
#ifndef FileOnly
  RemoveExplorerMenu;
#endif
  CleanDesktopData;
end;
