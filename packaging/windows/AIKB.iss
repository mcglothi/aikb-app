; AIKB release-candidate per-user installer (Inno Setup 6). Build:
;   build.ps1 runs it with the version and the folder of the built app.
; Conflict fixture (admin, VM only):
;   iscc /DAppVersion=0.0.9 /DLEGACY_ALLUSERS ... -> AIKB-Setup-LEGACY-allusers-0.0.9.exe
; Optional offline WebView2: /DBUNDLE_WEBVIEW2=path\to\MicrosoftEdgeWebView2RuntimeInstallerX64.exe

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\AIKB"
#endif
; AppId is fixed for every 2.x release: never change it, or upgrades break.
#define AppIdStr "{3A101C95-8378-4F78-8478-50488378CAEE}"
#define WV2Client "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

[Setup]
AppId={#StringChange(AppIdStr, "{", "{{")}
AppName=AIKB
AppVersion={#AppVersion}
AppPublisher=AIKB
AppVerName=AIKB {#AppVersion}
UninstallDisplayName=AIKB
UninstallDisplayIcon={app}\AIKB.exe
SetupIconFile=..\icons\aikb.ico
#ifdef LEGACY_ALLUSERS
PrivilegesRequired=admin
DefaultDirName={autopf}\AIKB
OutputBaseFilename=AIKB-Setup-LEGACY-allusers-{#AppVersion}
#else
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=
DefaultDirName={localappdata}\Programs\AIKB
OutputBaseFilename=AIKB-Setup-{#AppVersion}
#endif
DisableDirPage=yes
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
CloseApplications=force
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#ifdef AIKB_SETUP_X64
; Inno Setup 7 supports a native x64 setup executable.
SetupArchitecture=x64
#endif
OutputDir=..\..\dist\installer
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
; Unsigned by decision (2026-12-20): no paid Windows signing for the beta.

[Files]
#ifdef BUNDLE_WEBVIEW2
Source: "{#BUNDLE_WEBVIEW2}"; DestDir: "{tmp}"; DestName: "wv2setup.exe"; Flags: dontcopy
#endif

; ignoreversion + recursesubdirs: repair rewrites every app file.
; The programs come last: an assistant that connects again must not start a half-installed AIKB and lock its files.
Source: "{#SourceDir}\*"; Excludes: "\AIKB.exe,\aikb-cli.exe"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceDir}\AIKB.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\aikb-cli.exe"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
; An interrupted setup can leave Inno's own partially written temp files.
Type: files; Name: "{app}\is-*.tmp"

[UninstallDelete]
Type: files; Name: "{app}\AIKB.exe.old"
Type: files; Name: "{app}\aikb-cli.exe.old"
Type: filesandordirs; Name: "{app}\_internal.old"
Type: filesandordirs; Name: "{app}\git.old"
Type: files; Name: "{app}\is-*.tmp"
Type: dirifempty; Name: "{app}\_internal"
Type: dirifempty; Name: "{app}"

[Icons]
Name: "{userprograms}\AIKB"; Filename: "{app}\AIKB.exe"

[Run]
Filename: "{app}\AIKB.exe"; Description: "Open AIKB"; Flags: nowait postinstall skipifsilent

; Uninstall only files recorded by Inno. Leave user additions untouched.

[Code]
const
  UninstKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#AppIdStr}_is1';
  Synchronize = $00100000;
  WV2Key = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{#WV2Client}';

{ "Update now" in AIKB starts this setup with /AIKBRESULT, /AIKBAPP and /AIKBPID. }
var
  UpdateResult: String;
  Moved: String;  { names that this setup moved aside, each between slashes }
  UpdateDone, UpdateReopen, Aside: Boolean;

function OpenProcess(Access: DWORD; Inherit: BOOL; Pid: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(Handle: THandle; Milliseconds: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

function WaitForAikb(): Boolean;
var Handle: THandle; Started: String;
begin
  Result := True;
  UpdateResult := ExpandConstant('{param:AIKBRESULT|}');
  if UpdateResult = '' then Exit;
  Started := ExpandConstant('{param:AIKBSTARTED|}');
  Handle := OpenProcess(Synchronize, False, StrToIntDef(ExpandConstant('{param:AIKBPID|0}'), 0));
  if not FileExists(Started + '.cancelled') then SaveStringToFile(Started, 'started', False);
  if (Handle <> 0) and not FileExists(Started + '.cancelled') then begin
    Result := WaitForSingleObject(Handle, 60000) = 0;
    CloseHandle(Handle);
  end;
  { AIKB leaves this file when it stopped waiting for this setup, which may have started very late. }
  if FileExists(Started + '.cancelled') then begin
    UpdateResult := '';
    Result := False;
  end;
  UpdateReopen := Result;
  if not Result then Log('AIKB update: AIKB did not close or did not wait');
end;

{ Without its programs nothing can start AIKB while its files are replaced. Windows can rename a running program. }
procedure MoveAside(Name: String);
var Path: String;
begin
  Path := ExpandConstant('{app}\') + Name;
  DeleteFile(Path + '.old');
  if FileExists(Path) then
    if RenameFile(Path, Path + '.old') then Moved := Moved + '/' + Name + '/'
    else Log('AIKB: could not move aside ' + Name);
end;

procedure PutBack(Name: String);
var Path: String;
begin
  Path := ExpandConstant('{app}\') + Name;
  if not UpdateDone and (Pos('/' + Name + '/', Moved) > 0) then begin
    DeleteFile(Path);
    RenameFile(Path + '.old', Path);
  end;
  DeleteFile(Path + '.old');
end;

{ Close what runs from AIKB's folder: assistants' connections, and an open window. Only asks at first. }
procedure CloseOurs(Force: Boolean);
var Locator, Services, List, One: Variant; I, Code: Integer; Args, Path: String;
begin
  if WizardForm.PreparingNoRadio.Visible and WizardForm.PreparingNoRadio.Checked then Exit;  { "Do not close" }
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Services := Locator.ConnectServer('.', 'root\cimv2');
    List := Services.ExecQuery('SELECT Handle, ExecutablePath FROM Win32_Process WHERE ExecutablePath IS NOT NULL');
    for I := 0 to List.Count - 1 do begin
      One := List.ItemIndex(I);
      Path := One.ExecutablePath;
      if Pos(Lowercase(ExpandConstant('{app}\')), Lowercase(Path)) = 1 then begin
        Args := One.Handle;
        Args := '/PID ' + Args;
        if Force then Args := '/F ' + Args;
        Exec(ExpandConstant('{sys}\taskkill.exe'), Args, '', SW_HIDE, ewWaitUntilTerminated, Code);
        Log('AIKB: close ' + Path + ' ' + Args + ': ' + IntToStr(Code));
      end;
    end;
  except
    Log('AIKB: could not look for running programs: ' + GetExceptionMessage);
  end;
end;

{ A folder with an open file cannot be renamed. Then nothing has changed yet, and the setup stops. This has to
  happen in CurStepChanged(ssInstall): only there does Abort stop a setup. }
procedure MoveFolderAside(Name: String);
var Path: String; Tries: Integer;
begin
  Path := ExpandConstant('{app}\') + Name;
  if not DirExists(Path) then Exit;
  for Tries := 1 to 24 do begin
    DelTree(Path + '.old', True, True, True);  { an earlier setup may have left it }
    if not DirExists(Path + '.old') and RenameFile(Path, Path + '.old') then begin
      Moved := Moved + '/' + Name + '/';
      Exit;
    end;
    if (Tries = 1) or (Tries mod 4 = 0) then CloseOurs(Tries > 1);
    Sleep(500);
  end;
  Log('AIKB: could not move aside ' + Name + '; nothing was changed');
  SuppressibleMsgBox('Another program is using AIKB''s files, so AIKB was not changed.' + #13#10#13#10 +
    'Close your assistants and terminals, then run this setup again.', mbError, MB_OK, IDOK);
  Abort;
end;

procedure PutFolderBack(Name: String);
var Path: String;
begin
  Path := ExpandConstant('{app}\') + Name;
  if not UpdateDone and (Pos('/' + Name + '/', Moved) > 0) then begin
    DelTree(Path, True, True, True);
    Log('AIKB: putting back ' + Name);
    if not RenameFile(Path + '.old', Path) then Log('AIKB: could not put back ' + Name);
  end;
  if UpdateDone then DelTree(Path + '.old', True, True, True);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then begin
    Aside := True;
    MoveAside('aikb-cli.exe');
    MoveAside('AIKB.exe');
    MoveFolderAside('_internal');
    MoveFolderAside('git');
  end;
  if CurStep = ssPostInstall then UpdateDone := True;
end;

procedure DeinitializeSetup();
var Status, App: String; Code: Integer;
begin
  if Aside then begin
    PutFolderBack('git');
    PutFolderBack('_internal');
    PutBack('aikb-cli.exe');
    PutBack('AIKB.exe');
  end;
  if UpdateResult = '' then Exit;
  if UpdateDone then Status := 'updated' else Status := 'failed';
  SaveStringToFile(UpdateResult + '.tmp', Status, False);
  RenameFile(UpdateResult + '.tmp', UpdateResult);
  App := ExpandConstant('{param:AIKBAPP|}');
  if UpdateReopen and (App <> '') then
    if not Exec(App, '', ExtractFileDir(App), SW_SHOWNORMAL, ewNoWait, Code) then
      Log('AIKB update: could not open AIKB: ' + SysErrorMessage(Code));
end;

function VersionToken(var S: String): String;
var P: Integer;
begin
  P := Pos('.', S);
  if P = 0 then begin Result := S; S := ''; end
  else begin Result := Copy(S, 1, P - 1); Delete(S, 1, P); end;
end;

procedure SplitVersion(var Core: String; var Pre: String);
var P: Integer;
begin
  P := Pos('+', Core);
  if P > 0 then Core := Copy(Core, 1, P - 1);
  Pre := '';
  P := Pos('-', Core);
  if P > 0 then begin
    Pre := Copy(Core, P + 1, Length(Core));
    Core := Copy(Core, 1, P - 1);
  end;
end;

function CompareVer(A, B: String): Integer;
var X, Y, I: Integer; PreA, PreB, TokenA, TokenB: String;
begin
  SplitVersion(A, PreA);
  SplitVersion(B, PreB);
  Result := 0;
  for I := 1 to 4 do begin
    X := StrToIntDef(VersionToken(A), 0);
    Y := StrToIntDef(VersionToken(B), 0);
    if X < Y then begin Result := -1; Exit; end;
    if X > Y then begin Result := 1; Exit; end;
  end;
  { A final release has higher precedence than any prerelease of the same version. }
  if (PreA = '') and (PreB <> '') then begin Result := 1; Exit; end;
  if (PreB = '') and (PreA <> '') then begin Result := -1; Exit; end;
  while (PreA <> '') and (PreB <> '') do begin
    TokenA := VersionToken(PreA);
    TokenB := VersionToken(PreB);
    if TokenA <> TokenB then begin
      X := StrToIntDef(TokenA, -1);
      Y := StrToIntDef(TokenB, -1);
      if (X >= 0) and (Y >= 0) then begin
        if X < Y then Result := -1 else if X > Y then Result := 1;
      end else if X >= 0 then Result := -1
      else if Y >= 0 then Result := 1
      else if TokenA < TokenB then Result := -1 else Result := 1;
      if Result <> 0 then Exit;
    end;
  end;
  if PreA <> '' then Result := 1 else if PreB <> '' then Result := -1;
end;

function WebView2Present(): Boolean;
var V: String;
begin
  Result :=
    (RegQueryStringValue(HKLM32, WV2Key, 'pv', V) and (V <> '') and (V <> '0.0.0.0')) or
    (RegQueryStringValue(HKLM64, WV2Key, 'pv', V) and (V <> '') and (V <> '0.0.0.0')) or
    (RegQueryStringValue(HKCU, WV2Key, 'pv', V) and (V <> '') and (V <> '0.0.0.0'));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
#ifdef BUNDLE_WEBVIEW2
var ExitCode: Integer;
#endif
begin
  Result := '';
  if WebView2Present() then Exit;
  Result := 'Install the Microsoft Edge WebView2 Evergreen Runtime and retry. AIKB files were left unchanged.';
#ifdef BUNDLE_WEBVIEW2
  try
    ExtractTemporaryFile('wv2setup.exe');
    if not Exec(ExpandConstant('{tmp}\wv2setup.exe'), '/silent /install', '',
                SW_HIDE, ewWaitUntilTerminated, ExitCode) then Exit;
    Log('AIKB-M0 WebView2 installer exit=' + IntToStr(ExitCode));
    if ExitCode <> 0 then Exit;
    if WebView2Present() then Result := '';
  except
    Log('AIKB-M0 WebView2 setup failed: ' + GetExceptionMessage);
  end;
#endif
end;

function InitializeSetup(): Boolean;
var V, Loc: String;
begin
  Result := WaitForAikb();
  if not Result then Exit;
#ifndef LEGACY_ALLUSERS
  if RegQueryStringValue(HKLM64, UninstKey, 'DisplayVersion', V) or
     RegQueryStringValue(HKLM32, UninstKey, 'DisplayVersion', V) then begin
    if not RegQueryStringValue(HKLM64, UninstKey, 'InstallLocation', Loc) then
      RegQueryStringValue(HKLM32, UninstKey, 'InstallLocation', Loc);
    Log('AIKB-M0 decision=all-users-blocked version=' + V);
    SuppressibleMsgBox('An all-users AIKB ' + V + ' is installed at ' + Loc + '.' + #13#10 +
      'It was left unchanged and still works. Ask an administrator to remove it, then run this installer again.',
      mbError, MB_OK, IDOK);
    Result := False;
    Exit;
  end;
  if RegQueryStringValue(HKCU, UninstKey, 'DisplayVersion', V) then begin
    if CompareVer(V, '{#AppVersion}') > 0 then begin
      Log('AIKB-M0 decision=downgrade-blocked installed=' + V);
      SuppressibleMsgBox('A newer AIKB ' + V + ' is installed. It was left unchanged.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end else if CompareVer(V, '{#AppVersion}') = 0 then
      Log('AIKB-M0 decision=repair version=' + V)
    else
      Log('AIKB-M0 decision=update from=' + V + ' to={#AppVersion}');
  end else
    Log('AIKB-M0 decision=install version={#AppVersion}');
#endif
  if not WebView2Present() then
    Log('AIKB-M0 webview2=missing');
end;
