// The destination page hosts all interactive choices. Keep Inno's path editor,
// validation and directory picker, plus the original silent installation flow.
var
  DesktopChoice, StartChoice, MenuChoice: TNewCheckBox;
  SpaceText, ProgressText: TNewStaticText;
#ifndef ExternalToolsOnly
  ToolsChoice: TNewCheckBox;
  ToolNote: TNewStaticText;
  SystemTools: String;
#endif
  ProgressArt: TBitmapImage;
  InstallHeading: TNewStaticText;
  StartedAt: Int64;
  OldLeft, OldTop, OldWidth, OldHeight, NextLeft, CancelLeft: Integer;
  Editing, Initialized: Boolean;
  EditChange: TNotifyEvent;

function Asset(const Name: String): String;
begin
  ExtractTemporaryFile(Name + '.png');
  Result := ExpandConstant('{tmp}\') + Name + '.png';
end;

function Note(X, Y, W, H, FontHeight, Ink: Integer; const Text: String; Bold: Boolean): TNewStaticText;
begin
  Result := TNewStaticText.Create(WizardForm);
  Result.Parent := WizardForm.SelectDirPage;
  Result.AutoSize := False;
  Result.SetBounds(X, Y, W, H);
  Result.Font.Height := -ScaleY(FontHeight);
  Result.Font.Color := Ink;
  if Bold then Result.Font.Style := [fsBold];
  Result.Caption := Text;
end;

procedure Graphic(const Name: String; X, Y, W, H: Integer);
var
  Image: TBitmapImage;
begin
  Image := TBitmapImage.Create(WizardForm);
  Image.Parent := WizardForm.SelectDirPage;
  Image.AutoSize := False;
  Image.Stretch := True;
  Image.BackColor := clWhite;
  Image.PngImage.LoadFromFile(Asset(Name));
  Image.SetBounds(X, Y, W, H);
end;

function Choice(X, Y, W: Integer; const Text: String): TNewCheckBox;
begin
  Result := TNewCheckBox.Create(WizardForm);
  Result.Parent := WizardForm.SelectDirPage;
  Result.SetBounds(X, Y, W, ScaleY(26));
  Result.Caption := Text;
  Result.Font.Height := -ScaleY(14);
  Result.Font.Color := $48443C;
  Result.Color := clWhite;
end;

procedure RefreshSpace(Sender: TObject);
var
  Free, Total: Int64;
  Drive, Hint: String;
begin
  if (Sender = WizardForm.DirEdit) and (EditChange <> nil) then EditChange(Sender);
  Drive := ExtractFileDrive(WizardForm.DirEdit.Text);
#ifdef ExternalToolsOnly
  Hint := FmtMessage(CustomMessage('SpaceNeeded'), ['{#BaseMB}']);
#else
  if ToolsChoice.Checked then begin
    Hint := FmtMessage(CustomMessage('SpaceNeeded'), ['{#SizeMB}']);
    ToolNote.Caption := CustomMessage('ToolsBundled');
  end else begin
    Hint := FmtMessage(CustomMessage('SpaceNeeded'), ['{#BaseMB}']);
    if SystemTools <> '' then ToolNote.Caption := CustomMessage('ToolsFound')
    else ToolNote.Caption := CustomMessage('ToolsMissing');
  end;
#endif
  if (Length(Drive) = 2) and GetSpaceOnDisk64(AddBackslash(Drive), Free, Total) then
    Hint := Hint + '     ·     ' + FmtMessage(CustomMessage('SpaceAvailable'), [Drive, Format('%.1f', [Free / 1073741824.0])]);
  SpaceText.Caption := Hint;
end;

function SetWindowTheme(Wnd: HWND; SubApp, SubId: String): Integer;
  external 'SetWindowTheme@uxtheme.dll stdcall';

procedure InitializeWizard;
var
  W, H, X, T, Gap, Thumb, ButtonSize, TitleWidth: Integer;
  SubTitle: String;
begin
  if IsUpgrade then begin
    WizardForm.DirEdit.Text := PreviousDir;
    WizardForm.DirEdit.ReadOnly := True;
    WizardForm.DirBrowseButton.Enabled := False;
  end;
  if WizardSilent then Exit;
  if IsUpgrade then begin
    if PreviousVersion = '{#BuildVersion}' then begin
      ActionName := 'Repair';
      SubTitle := CustomMessage('RepairHint');
    end else begin
      ActionName := 'Update';
      SubTitle := FmtMessage(CustomMessage('UpdateHint'), [PreviousVersion]);
    end;
  end else begin
    ActionName := 'Install';
    SubTitle := CustomMessage('InstallHint');
  end;
  with WizardForm do begin
    OldLeft := InnerNotebook.Left;
    OldTop := InnerNotebook.Top;
    OldWidth := InnerNotebook.Width;
    OldHeight := InnerNotebook.Height;
    NextLeft := NextButton.Left;
    CancelLeft := CancelButton.Left;
    W := InnerPage.ClientWidth;
    H := InnerPage.ClientHeight;
    X := ScaleX(30);
    SelectDirBitmapImage.Hide;
    SelectDirLabel.Hide;
    SelectDirBrowseLabel.Hide;
    DiskSpaceLabel.Hide;
    SelectDirPage.Color := clWhite;
    Thumb := ScaleY(58);
    T := ScaleY(20);
    Graphic('logo', X, T, Thumb, Thumb);
    Graphic('media', W - X - ScaleY(194), ScaleY(2), ScaleY(184), ScaleY(100));
    TitleWidth := W - X * 2 - Thumb - ScaleY(194) - ScaleX(20);
    Note(X + Thumb + ScaleX(14), T - ScaleY(4), TitleWidth, ScaleY(39), 26, $262420, 'EasyFormat', True);
    Note(X + Thumb + ScaleX(15), T + ScaleY(37), TitleWidth, ScaleY(23), 13, $6E675D, SubTitle, False);
    T := ScaleY(105);
    Note(X, T, W - X * 2, ScaleY(24), 16, $262420, CustomMessage('InstallLocation'), True);
    T := T + ScaleY(28);
    ButtonSize := ScaleX(88);
    DirBrowseButton.Anchors := [akLeft, akTop];
    DirEdit.Anchors := [akLeft, akTop];
    DirBrowseButton.SetBounds(W - X - ButtonSize, T, ButtonSize, ScaleY(32));
    DirEdit.Font.Height := -ScaleY(15);
    DirEdit.SetBounds(X, T + ScaleY(2), W - X * 2 - ButtonSize - ScaleX(10), ScaleY(28));
    SpaceText := Note(X, T + ScaleY(42), W - X * 2, ScaleY(22), 13, $6E675D, '', False);
    T := T + ScaleY(76);
    Note(X, T, W - X * 2, ScaleY(25), 16, $262420, CustomMessage('InstallOptions'), True);
    T := T + ScaleY(26);
    Gap := (W - X * 2) div 2;
    DesktopChoice := Choice(X, T, Gap, CustomMessage('DesktopShortcut'));
    StartChoice := Choice(X + Gap, T, Gap, CustomMessage('StartShortcut'));
    MenuChoice := Choice(X, T + ScaleY(29), W - X * 2,
                         FmtMessage(CustomMessage('ExplorerOption'), [CustomMessage('ExplorerLabel')]));
#ifdef ExternalToolsOnly
    Note(X, T + ScaleY(61), W - X * 2, ScaleY(22), 14, $48443C, CustomMessage('ExternalTools'), False);
    Note(X, T + ScaleY(84), W - X * 2, ScaleY(22), 13, $6E675D, CustomMessage('ExternalHint'), False);
#else
    SystemTools := FindSystemTools;
    ToolsChoice := Choice(X, T + ScaleY(58), W - X * 2, CustomMessage('ToolsChoice'));
    ToolNote := Note(X + ScaleX(18), T + ScaleY(84), W - X * 2 - ScaleX(18),
                     ScaleY(22), 13, $6E675D, '', False);
    if SystemTools <> '' then begin
      ToolNote.Hint := SystemTools;
      ToolNote.ShowHint := True;
    end;
#endif
    if IsUpgrade then
      Note(X, H - ScaleY(32), W - X * 2, ScaleY(21), 13, $6E675D, CustomMessage('KeepSettings'), False)
    else
      Note(X, H - ScaleY(32), W - X * 2, ScaleY(21), 13, $6E675D, CustomMessage('AccountNote'), False);
    EditChange := DirEdit.OnChange;
    DirEdit.OnChange := @RefreshSpace;
#ifndef ExternalToolsOnly
    ToolsChoice.OnClick := @RefreshSpace;
#endif
    // Use the same palette for the installation phase. Keep Inno's status
    // and filename labels for live file changes and translated error details.
    T := H div 2 + ScaleY(12);
    ProgressArt := TBitmapImage.Create(WizardForm);
    ProgressArt.Parent := InstallingPage;
    ProgressArt.Stretch := True;
    ProgressArt.BackColor := clWhite;
    ProgressArt.PngImage.LoadFromFile(ExpandConstant('{tmp}\media.png'));
    ProgressArt.SetBounds((W - ScaleY(220)) div 2, ScaleY(24), ScaleY(220), ScaleY(120));
    InstallHeading := Note(X, T - ScaleY(54), W - X * 2, ScaleY(36), 22,
                           $262420, CustomMessage('InstallHeading'), True);
    InstallHeading.Parent := InstallingPage;
    StatusLabel.Anchors := [akTop, akLeft];
    FilenameLabel.Anchors := [akTop, akLeft];
    StatusLabel.SetBounds(X, T, W - X * 2, ScaleY(24));
    FilenameLabel.SetBounds(X, T + ScaleY(24), W - X * 2, ScaleY(24));
    FilenameLabel.Font.Color := $6E675D;
    ProgressGauge.Anchors := [akTop, akLeft];
    ProgressGauge.SetBounds(X, T + ScaleY(64), W - X * 2, ScaleY(14));
    ProgressText := Note(X, T + ScaleY(88), W - X * 2, ScaleY(26), 14, $004E71, '0%', False);
    ProgressText.Parent := InstallingPage;
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if WizardSilent then Exit;
  with WizardForm do begin
    if CurPageID = wpFinished then begin
      // Showing the inner header again here would replace the completion page.
      OuterNotebook.ActivePage := FinishedPage;
      Exit;
    end;
    if CurPageID = wpSelectDir then begin
      Editing := True;
      MainPanel.Hide;
      InnerNotebook.SetBounds(0, 0, InnerPage.ClientWidth, InnerPage.ClientHeight);
      // Keep native keyboard handling and match the adjacent Cancel button.
      NextButton.Caption := CustomMessage('Action' + ActionName);
      NextButton.SetBounds(InnerPage.ClientWidth - ScaleX(30) - CancelButton.Width,
                           CancelButton.Top, CancelButton.Width, CancelButton.Height);
      CancelButton.Left := NextButton.Left - CancelButton.Width - ScaleX(12);
      if not Initialized then begin
        DesktopChoice.Checked := (not IsUpgrade) or FileExists(ExpandConstant('{userdesktop}\{#Product}.lnk'));
        StartChoice.Checked := (not IsUpgrade) or FileExists(ExpandConstant('{userprograms}\{#Product}.lnk'));
        MenuChoice.Checked := IsUpgrade and HasInstalledMenu;
#ifndef ExternalToolsOnly
        if IsUpgrade then ToolsChoice.Checked := PreviousTools
        else ToolsChoice.Checked := SystemTools = '';
#endif
        Initialized := True;
      end;
      RefreshSpace(nil);
      WizardForm.ActiveControl := NextButton;
    end else if Editing then begin
      Editing := False;
      NextButton.Left := NextLeft;
      CancelButton.Left := CancelLeft;
      MainPanel.Show;
      InnerNotebook.SetBounds(OldLeft, OldTop, OldWidth, OldHeight);
    end;
    if CurPageID = wpInstalling then begin
      Editing := True;
      MainPanel.Hide;
      InnerNotebook.SetBounds(0, 0, InnerPage.ClientWidth, InnerPage.ClientHeight);
      // Style only the built-in progress control. Inno owns its position,
      // Windows repaints it even if the installer is busy unpacking files.
      SetWindowTheme(ProgressGauge.Handle, ' ', ' ');
      SendMessage(ProgressGauge.Handle, $0409, 0, $49CAF5); // PBM_SETBARCOLOR
      SendMessage(ProgressGauge.Handle, $2001, 0, $BDF0FF); // PBM_SETBKCOLOR
    end;
  end;
end;

function TaskFlag(const Name: String; Enabled: Boolean): String;
begin
  if Enabled then Result := Name else Result := '!' + Name;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Problem, Selections: String;
begin
  Result := True;
  if CurPageID <> wpSelectDir then Exit;
  if IsUpgrade then WizardForm.DirEdit.Text := PreviousDir;
  Problem := DestinationIssue;
  if Problem <> '' then begin
    SuppressibleMsgBox(Problem, mbError, MB_OK, IDOK);
    Result := False;
    Exit;
  end;
  if not WizardSilent then begin
    Selections := TaskFlag('desktopicon', DesktopChoice.Checked) + ',' +
      TaskFlag('startmenuicon', StartChoice.Checked) + ',' + TaskFlag('explorermenu', MenuChoice.Checked);
#ifndef ExternalToolsOnly
    if not ToolsChoice.Checked and (SystemTools = '') then
      if MsgBox(FmtMessage(CustomMessage('ToolsConfirm'), [#13#10#13#10]),
          mbConfirmation, MB_YESNO or MB_DEFBUTTON2) <> IDYES then begin
        Result := False;
        Exit;
      end;
    Selections := Selections + ',' + TaskFlag('ffmpeg', ToolsChoice.Checked);
#endif
    WizardSelectTasks(Selections);
  end;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := PageID = wpSelectTasks;
end;

function UptimeMS: Int64;
  external 'GetTickCount64@kernel32.dll stdcall';

procedure CurInstallProgressChanged(CurProgress, MaxProgress: Integer);
var
  Elapsed, Remaining: Int64;
  Status: String;
  Percent: Integer;
begin
  if WizardSilent or (MaxProgress <= 0) then Exit;
  // Multiply before integer division. Show 100% only after all files finish.
  Percent := (Int64(CurProgress) * 100) div MaxProgress;
  if StartedAt = 0 then StartedAt := UptimeMS;
  Elapsed := UptimeMS - StartedAt;
  Status := IntToStr(Percent) + '%';
  if (Elapsed > 800) and (CurProgress > MaxProgress div 20) and (CurProgress < MaxProgress) then begin
    Remaining := (Elapsed * (MaxProgress - CurProgress) div CurProgress + 999) div 1000;
    Status := Status + '    ·    ' + FmtMessage(CustomMessage('TimeLeft'), [IntToStr(Remaining)]);
  end;
  ProgressText.Caption := Status;
end;
