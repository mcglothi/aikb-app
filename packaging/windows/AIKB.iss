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
CloseApplications=yes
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
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; An interrupted setup can leave Inno's own partially written temp files.
Type: files; Name: "{app}\is-*.tmp"

[UninstallDelete]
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
  WV2Key = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{#WV2Client}';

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
  Result := True;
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
