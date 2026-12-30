; The setup wizard for Windows. Built by tools/build_installer.py, which passes
; Version, Program (the unpacked release), Python, Pictures and Output.
#define Name "SortaPix"
#define Page "https://github.com/TNTGuerrilla/SortaPix"

[Setup]
AppId={{6B0E5B0E-6C3B-4D0C-9B7E-5A5E1F0C7D21}
AppName={#Name}
AppVersion={#Version}
AppVerName={#Name} {#Version}
AppPublisher=TNTGuerrilla
AppPublisherURL={#Page}
AppSupportURL={#Page}
DefaultDirName={autopf}\{#Name}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=no
UsePreviousTasks=yes
LicenseFile={#Program}\LICENSE
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern dynamic
WizardImageFile={#Pictures}\side.png
WizardImageFileDynamicDark={#Pictures}\side.png
WizardSmallImageFile={#Pictures}\corner.png
WizardSmallImageFileDynamicDark={#Pictures}\corner.png
SetupIconFile={#Program}\static\favicon.ico
UninstallDisplayIcon={app}\static\favicon.ico
UninstallDisplayName={#Name}
OutputDir={#Output}
OutputBaseFilename=SortaPix-{#Version}-setup
Compression=lzma2/max
SolidCompression=yes
CloseApplications=no

[Messages]
WizardSelectTasks=How should SortaPix run?
SelectTasksDesc=You can change all of this later.
SelectTasksLabel2=Choose what you want, then click Next.

[Tasks]
Name: lan; Description: "Let phones and computers in my home network open SortaPix (Windows asks for permission once)"
Name: startup; Description: "Start SortaPix with Windows"
Name: desktopicon; Description: "Put a shortcut on the desktop"
Name: tesseract; Description: "Read the text in photos, so that you can search for it (installs Tesseract, which asks for permission)"; Check: not HasTesseract

[Files]
Source: "{#Program}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "{#Python}\*"; DestDir: "{app}\python"; Excludes: "__pycache__,\Lib\test,\Lib\idlelib,\include,\libs,\Scripts"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#Name}"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\main_web.py"" --tray"; WorkingDir: "{app}"; IconFilename: "{app}\static\favicon.ico"
Name: "{autodesktop}\{#Name}"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\main_web.py"" --tray"; WorkingDir: "{app}"; IconFilename: "{app}\static\favicon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\main_web.py"" --tray"; WorkingDir: "{app}"; Description: "Start SortaPix"; Flags: postinstall nowait skipifsilent; Check: IsReady

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\.venv-unfinished"
Type: filesandordirs; Name: "{app}\.venv-update"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\models"
Type: filesandordirs; Name: "{app}\face_models"
Type: filesandordirs; Name: "{app}\places365"
Type: filesandordirs; Name: "{app}\analyzer"
Type: filesandordirs; Name: "{app}\backend"
Type: filesandordirs; Name: "{app}\database"
Type: filesandordirs; Name: "{app}\utils"
Type: filesandordirs; Name: "{app}\tools"
Type: filesandordirs; Name: "{app}\templates"
Type: filesandordirs; Name: "{app}\__pycache__"
Type: files; Name: "{app}\*.py"
Type: files; Name: "{app}\*.pt"
Type: files; Name: "{app}\release.json"
Type: files; Name: "{app}\data\logs\install.log"
Type: dirifempty; Name: "{app}\data\logs"
Type: dirifempty; Name: "{app}\static"
Type: dirifempty; Name: "{app}\data\media"
Type: dirifempty; Name: "{app}\data"
Type: dirifempty; Name: "{app}"

[Code]
const
  Processor = 0;
  Card = 1;
  Rule = 'SortaPix';

var
  CardPage: TInputOptionWizardPage;
  CardPackages: String;
  Ready, WasThere, CancelPressed: Boolean;

function HasTesseract: Boolean;
begin
  Result := FileExists(ExpandConstant('{commonpf64}\Tesseract-OCR\tesseract.exe'));
end;

function IsReady: Boolean;
begin
  Result := Ready;
end;

{ The same as card_for in install.py, which is not there yet. }
function FindCard: String;
var
  Output: TExecOutput;
  Code, I, Major: Integer;
  Number: String;
begin
  Result := 'none';
  try
    if not ExecAndCaptureOutput(ExpandConstant('{sys}\nvidia-smi.exe'), '--query-gpu=compute_cap --format=csv,noheader',
                                '', SW_HIDE, ewWaitUntilTerminated, Code, Output) or (Code <> 0) then
      Exit;
  except
    Exit;
  end;
  for I := 0 to GetArrayLength(Output.StdOut) - 1 do begin
    Number := Trim(Output.StdOut[I]);
    if Pos('.', Number) > 0 then
      Number := Copy(Number, 1, Pos('.', Number) - 1);
    Major := StrToIntDef(Number, 0);
    if Major >= 12 then
      Result := 'cu128'
    else if (Major >= 5) and (Result = 'none') then
      Result := 'cu126';
  end;
end;

procedure InitializeWizard;
begin
  { It only knows the files in here, and not the packages. }
  WizardForm.DiskSpaceLabel.Visible := False;
  CardPackages := FindCard;
  CardPage := CreateInputOptionPage(wpSelectDir, 'Processor or graphics card',
    'What should SortaPix use to look through your photos?',
    'Both find the same things. An NVIDIA graphics card is about twice as fast, but needs a larger download.', True, False);
  CardPage.Add('Processor (downloads about 0.4 GB, uses about 2 GB)');
  CardPage.Add('NVIDIA graphics card (downloads about 3 GB, uses about 5 GB)');
  if CardPackages = 'none' then begin
    CardPage.CheckListBox.ItemEnabled[Card] := False;
    CardPage.CheckListBox.ItemCaption[Card] := 'NVIDIA graphics card (none was found that SortaPix can use)';
    CardPage.SelectedValueIndex := Processor;
  end else
    CardPage.SelectedValueIndex := Card;
  if ExpandConstant('{param:CARD|}') = 'none' then
    CardPage.SelectedValueIndex := Processor;
end;

{ The same numbers as NEEDED in install.py. }
function NextButtonClick(CurPageID: Integer): Boolean;
var
  Free, Total: Int64;
  Needed: Integer;
begin
  Result := True;
  if CurPageID <> CardPage.ID then
    Exit;
  Needed := 4;
  if CardPage.SelectedValueIndex = Card then
    Needed := 11;
  if GetSpaceOnDisk64(ExtractFileDrive(WizardDirValue), Free, Total) and (Free div 1073741824 < Needed) then begin
    SuppressibleMsgBox(Format('SortaPix needs %d GB on drive %s while it is being installed, and %d GB are free. ' +
      'Make some room, or go back and choose a folder on another drive.', [Needed, ExtractFileDrive(WizardDirValue), Integer(Free div 1073741824)]), mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

function RunPython(Python, Parameters: String): Integer;
begin
  if not Exec(ExpandConstant('{app}\') + Python, Parameters, ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Result) then
    Result := -1;
end;

{ Files of a SortaPix that runs cannot be replaced. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  WasThere := FileExists(ExpandConstant('{app}\.venv\Scripts\python.exe'));
  if WasThere and (RunPython('.venv\Scripts\python.exe', '"' + ExpandConstant('{app}\main_web.py') + '" --quit') = 1) then
    Result := 'SortaPix is still running. Quit it with a right-click on its icon next to the clock, and try again.';
end;

procedure PressCancel(Sender: TObject);
begin
  if MsgBox('Stop the installation?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    CancelPressed := True;
end;

{ Adds the lines that are new in this file, and complete. }
procedure ShowLines(Box: TNewMemo; FileName: String; var Seen: Integer);
var
  All, New: AnsiString;
  Last: Integer;
begin
  if not LoadStringFromLockedFile(FileName, All) then
    Exit;
  New := Copy(All, Seen + 1, Length(All));
  Last := Length(New);
  while (Last > 0) and (New[Last] <> #10) do
    Last := Last - 1;
  if Last = 0 then
    Exit;
  Seen := Seen + Last;
  while (Last > 0) and ((New[Last] = #10) or (New[Last] = #13)) do
    Last := Last - 1;
  { All at once, as the box would flicker otherwise. It scrolls along. }
  Box.Lines.Add(UTF8Decode(Copy(New, 1, Last)));
end;

{ Runs install.py and shows how far it is. Returns what went wrong, or nothing. }
function InstallPackages: String;
var
  Progress: TOutputProgressWizardPage;
  Box: TNewMemo;
  Status, Lines, Cancel, Ended, Chosen, Text, Detail, Previous: String;
  Line: AnsiString;
  Code, Split, Seen: Integer;
begin
  Status := ExpandConstant('{tmp}\status');
  Lines := ExpandConstant('{tmp}\lines');
  Cancel := ExpandConstant('{tmp}\cancel');
  Ended := ExpandConstant('{tmp}\ended');
  DeleteFile(Status); DeleteFile(Lines); DeleteFile(Cancel); DeleteFile(Ended);
  Chosen := 'none';
  if CardPage.SelectedValueIndex = Card then
    Chosen := CardPackages;
  CancelPressed := False;
  Text := '';
  Progress := CreateOutputProgressPage('Getting the packages',
    'SortaPix downloads what it needs, or uses what was downloaded earlier. This takes a few minutes, or longer with a slow connection.');
  Box := TNewMemo.Create(Progress);
  Box.Parent := Progress.Surface;
  Box.Left := 0;
  Box.Top := Progress.ProgressBar.Top + Progress.ProgressBar.Height + ScaleY(12);
  Box.Width := Progress.SurfaceWidth;
  Box.Height := Progress.SurfaceHeight - Box.Top;
  Box.Anchors := [akLeft, akTop, akRight, akBottom];
  Box.ReadOnly := True;
  Box.ScrollBars := ssVertical;
  Seen := 0;
  Progress.Show;
  try
    WizardForm.CancelButton.Visible := True;
    WizardForm.CancelButton.Enabled := True;
    WizardForm.CancelButton.OnClick := @PressCancel;
    Progress.SetText('Preparing Python', '');
    if not Exec(ExpandConstant('{cmd}'), '/S /C ""' + ExpandConstant('{app}\python\python.exe') + '" "' +
                ExpandConstant('{app}\install.py') + '" --card ' + Chosen + ' --status "' + Status + '" --lines "' + Lines + '" --cancel "' +
                Cancel + '" & call echo %^errorlevel%> "' + Ended + '""', ExpandConstant('{app}'), SW_HIDE, ewNoWait, Code) then begin
      Result := 'Python could not be started. ' + SysErrorMessage(Code);
      Exit;
    end;
    while not FileExists(Ended) do begin
      if LoadStringFromFile(Status, Line) then begin
        Split := Pos('|', String(Line));
        if Split > 0 then begin
          Progress.SetProgress(StrToIntDef(Copy(String(Line), 1, Split - 1), 0), 100);
          Line := Copy(Line, Split + 1, Length(Line));
          Split := Pos('|', String(Line));
          Detail := Copy(String(Line), 1, Split - 1);
          Text := UTF8Decode(Copy(Line, Split + 1, Length(Line)));
          if Text + Detail <> Previous then
            Progress.SetText(Text, Detail);
          Previous := Text + Detail;
        end;
      end;
      ShowLines(Box, Lines, Seen);
      if CancelPressed and not FileExists(Cancel) then begin
        SaveStringToFile(Cancel, '', False);
        Progress.SetText('Stopping', '');
      end;
      Progress.SetProgress(Progress.ProgressBar.Position, 100);
      Sleep(100);
    end;
    Sleep(100);
    if LoadStringFromFile(Status, Line) then begin
      Line := Copy(Line, Pos('|', String(Line)) + 1, Length(Line));
      Text := UTF8Decode(Copy(Line, Pos('|', String(Line)) + 1, Length(Line)));
    end;
    LoadStringFromFile(Ended, Line);
    if Trim(String(Line)) = '0' then
      Result := ''
    else if CancelPressed then
      Result := 'cancelled'
    else
      Result := Text;
  finally
    Progress.Hide;
  end;
end;

function HasRule: Boolean;
var
  Code: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\netsh.exe'), 'advfirewall firewall show rule name="' + Rule + '"', '', SW_HIDE,
                 ewWaitUntilTerminated, Code) and (Code = 0);
end;

procedure RemoveRule;
var
  Code: Integer;
begin
  if HasRule then
    ShellExec('runas', ExpandConstant('{sys}\netsh.exe'), 'advfirewall firewall delete rule name="' + Rule + '"', '', SW_HIDE,
              ewWaitUntilTerminated, Code);
end;

function PowerShell: String;
begin
  Result := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
end;

{ The number and the name of the network that leads to the internet, if Windows
  treats it as a public one. Windows 11 does that with every new network. }
function FindPublicNetwork(var Name: String): Integer;
var
  Output: TExecOutput;
  Code, I, Split: Integer;
begin
  Result := 0;
  try
    if not ExecAndCaptureOutput(PowerShell, '-NoProfile -NonInteractive -Command "Get-NetConnectionProfile | ' +
        'Where-Object { $_.NetworkCategory -eq ''Public'' -and $_.IPv4Connectivity -eq ''Internet'' } | ' +
        'Select-Object -First 1 | ForEach-Object { ''{0}|{1}'' -f $_.InterfaceIndex, $_.Name }"',
        '', SW_HIDE, ewWaitUntilTerminated, Code, Output) then
      Exit;
  except
    Exit;
  end;
  for I := 0 to GetArrayLength(Output.StdOut) - 1 do begin
    Split := Pos('|', Output.StdOut[I]);
    if (Result = 0) and (Split > 0) then begin
      Result := StrToIntDef(Copy(Output.StdOut[I], 1, Split - 1), 0);
      Name := Copy(Output.StdOut[I], Split + 1, Length(Output.StdOut[I]));
    end;
  end;
end;

{ For a text in single quotes. PowerShell takes all of these for one. }
function Quoted(Text: String): String;
var
  I: Integer;
begin
  Result := '';
  for I := 1 to Length(Text) do begin
    Result := Result + Text[I];
    if (Text[I] = #39) or (Text[I] = #$2018) or (Text[I] = #$2019) or (Text[I] = #$201A) or (Text[I] = #$201B) then
      Result := Result + Text[I];
  end;
  Result := #39 + Result + #39;
end;

{ Lets the home network in, all with one question from Windows. }
procedure AllowOthers;
var
  Network, Code: Integer;
  Name, Command: String;
begin
  Network := FindPublicNetwork(Name);
  if (Network > 0) and (MsgBox('Is "' + Name + '" your home network?' + #13#10#13#10 +
      'Windows treats it as a public network, like one in a cafe, and lets no other device open SortaPix there.' + #13#10#13#10 +
      'Yes: Windows treats it as a private network from now on, so your phone can open SortaPix.' + #13#10 +
      'No: Nothing changes, and only this computer can open SortaPix there.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) <> IDYES) then
    Network := 0;
  Command := '& ' + Quoted(ExpandConstant('{sys}\netsh.exe')) + ' advfirewall firewall ';
  Command := Command + 'delete rule name=' + Rule + '; ' + Command + 'add rule name=' + Rule +
    ' dir=in action=allow protocol=TCP localport=8000 profile=private ' +
    Quoted('program=' + ExpandConstant('{app}\python\python.exe'));
  if Network > 0 then
    Command := Command + '; Set-NetConnectionProfile -InterfaceIndex ' + IntToStr(Network) + ' -NetworkCategory Private';
  ShellExec('runas', PowerShell, '-NoProfile -NonInteractive -Command "' + Command + '"', '', SW_HIDE, ewWaitUntilTerminated, Code);
  if not HasRule or ((Network > 0) and (FindPublicNetwork(Name) = Network)) then
    MsgBox('Windows does not let other devices in yet, so only this computer can open SortaPix. ' +
           'The README says how to change that later, under "If your phone cannot open SortaPix".', mbInformation, MB_OK);
end;

procedure SetUp;
var
  Code: Integer;
  Others: String;
begin
  Others := 'no';
  if WizardIsTaskSelected('lan') then
    Others := 'yes';
  if RunPython('.venv\Scripts\python.exe', '"' + ExpandConstant('{app}\main_web.py') + '" --other-devices ' + Others) <> 0 then
    SuppressibleMsgBox('Whether other devices can open SortaPix could not be saved. Please check it on the Settings page.',
                       mbError, MB_OK, IDOK);
  if WizardIsTaskSelected('startup') then
    RunPython('.venv\Scripts\python.exe', '"' + ExpandConstant('{app}\main_web.py') + '" --start-with-windows');
  if not WizardSilent then
    if WizardIsTaskSelected('lan') then
      AllowOthers
    else
      RemoveRule;
  if WizardIsTaskSelected('tesseract') and not WizardSilent then
    if not Exec('winget.exe', 'install --id UB-Mannheim.TesseractOCR -e --accept-source-agreements --accept-package-agreements',
                '', SW_SHOW, ewWaitUntilTerminated, Code) or not HasTesseract then
      MsgBox('Tesseract was not installed. SortaPix works without it, but does not read the text in photos. ' +
             'You can install it later. The README says how.', mbInformation, MB_OK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Problem: String;
  Code: Integer;
begin
  if CurStep <> ssPostInstall then
    Exit;
  repeat
    Problem := InstallPackages;
    Ready := Problem = '';
  until Ready or (Problem = 'cancelled') or WizardSilent or
        (MsgBox(Problem + #13#10#13#10 + 'Try again?', mbError, MB_RETRYCANCEL) = IDCANCEL);
  if Ready then
    SetUp
  else if not WasThere then
    { Leaves nothing behind. }
    Exec(ExpandConstant('{uninstallexe}'), '/VERYSILENT /SUPPRESSMSGBOXES', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and not Ready then begin
    WizardForm.FinishedHeadingLabel.Caption := 'SortaPix was not installed';
    if WasThere then
      WizardForm.FinishedLabel.Caption := 'The packages are missing. Start this setup again to finish it.'
    else
      WizardForm.FinishedLabel.Caption := 'Nothing was left on this computer. You can start this setup again at any time.';
    WizardForm.RunList.Visible := False;
  end;
end;

function GetCustomSetupExitCode: Integer;
begin
  Result := 0;
  if not Ready then
    Result := 20;
end;

function InitializeUninstall: Boolean;
begin
  Result := True;
  if FileExists(ExpandConstant('{app}\.venv\Scripts\python.exe')) then
    if RunPython('.venv\Scripts\python.exe', '"' + ExpandConstant('{app}\main_web.py') + '" --quit') = 1 then begin
      SuppressibleMsgBox('SortaPix is still running. Quit it with a right-click on its icon next to the clock, and try again.',
                         mbError, MB_OK, IDOK);
      Result := False;
    end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep <> usUninstall then
    Exit;
  if FileExists(ExpandConstant('{app}\data\media\metadata.db')) and
     (SuppressibleMsgBox('Keep what SortaPix knows about your photos?' + #13#10#13#10 +
        'These are the tags, names, albums and users. If you install SortaPix again later, they are still there. ' +
        'Your photos stay in any case.', mbConfirmation, MB_YESNO, IDYES) = IDNO) then
    RunPython('python\python.exe', '"' + ExpandConstant('{app}\uninstall.py') + '" --data');
  RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'SortaPix');
  if not UninstallSilent then
    RemoveRule;
end;
