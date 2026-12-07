; Inno Setup script for X-Haptic Bridge Toolkit.
; Build:  ISCC.exe /DAppVersion=2.0.0 packaging\x-haptic-bridge.iss   (build.ps1 passes the version)
;
; Ships ONLY this project's own files (dist\X-Haptic-Bridge). The USB/IP client and the
; Flydigi xHaptics Engine are third-party software: they are never bundled. The dashboard's
; Fix & Install wizard downloads them from their official sources and verifies size + SHA-256.

#ifndef AppVersion
  #define AppVersion "2.0.0"
#endif
#define AppName "X-Haptic Bridge Toolkit"
#define AppExe "X-Haptic-Bridge.exe"
#define SrcDir "..\dist\X-Haptic-Bridge"

[Setup]
; Fixed AppId: upgrades and repairs reuse the same installation and uninstall entry.
AppId={{6F1C2A3B-7D4E-4B8A-9C21-5E0F3A9B7D12}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=X-Haptic Bridge contributors
AppPublisherURL=https://github.com/rezytijo/flydigi-xhaptics-bridge-english
DefaultDirName={autopf}\X-Haptic Bridge
DefaultGroupName=X-Haptic Bridge
DisableProgramGroupPage=yes
; Admin: the install folder must not be user-writable because the optional auto-start
; task runs the dashboard with highest privileges.
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist
OutputBaseFilename=X-Haptic-Bridge-Setup-{#AppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; The running dashboard (single-instance mutex) is handled in [Code]: an in-app update
; (/XHUPDATE) waits for the app to exit; otherwise the user is asked to close it.
CloseApplications=yes
RestartApplications=no
LicenseFile=..\LICENSE
VersionInfoVersion={#AppVersion}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Program files (always replaced on upgrade / repair).
Source: "{#SrcDir}\*"; DestDir: "{app}"; Excludes: "motor_config.json,app.ini,*.log"; Flags: ignoreversion recursesubdirs createallsubdirs
; User-tunable haptics config: installed once, never overwritten by an upgrade.
; The program folder stays admin-only (it holds app.ini, whose paths an elevated task may
; execute); only this data file is made user-modifiable so haptics can be tuned without
; elevation.
Source: "{#SrcDir}\motor_config.json"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall; Permissions: users-modify
Source: "{#SrcDir}\motor_config.defaults.json"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
Name: "{app}\backup"

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "Open the X-Haptic Bridge dashboard"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent runasoriginaluser
; In-app update: reopen the dashboard (and restart the bridge if it was running).
Filename: "{app}\{#AppExe}"; Parameters: "{code:RelaunchArgs}"; Flags: nowait runasoriginaluser; Check: IsAppUpdate

[UninstallRun]
; Remove the optional auto-start tasks (new and legacy names); harmless if absent.
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""X-Haptic-Bridge"" /F"; Flags: runhidden; RunOnceId: "DelTask"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""X-Haptic-Bridge-Win2"" /F"; Flags: runhidden; RunOnceId: "DelTaskLegacy"
; Stop bridge processes started from this folder only (other programs may also be called server.exe).
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -Command ""Get-Process server,k5_writer -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -like '{app}\*' } | Stop-Process -Force"""; Flags: runhidden; RunOnceId: "KillBridge"

[UninstallDelete]
; Runtime artefacts the bridge creates next to itself. Haptics tuning (motor_config.json) and
; settings in %APPDATA% are kept for a reinstall unless removed from the dashboard's
; Uninstall page ("User configuration").
Type: files; Name: "{app}\*.log"
Type: files; Name: "{app}\*.log.1"
Type: files; Name: "{app}\.engine-started.json"
Type: files; Name: "{app}\.manual-start-verified"
Type: files; Name: "{app}\app.ini"
Type: filesandordirs; Name: "{app}\backup"
Type: dirifempty; Name: "{app}"

[Code]
const
  AppMutexName = 'apex-haptic-bridge-singleton';

function HasParam(const P: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), P) = 0 then
      Result := True;
end;

function IsAppUpdate: Boolean;
begin
  Result := HasParam('/XHUPDATE');
end;

function RelaunchArgs(Param: String): String;
begin
  if HasParam('/XHSTART') then
    Result := '--start'
  else
    Result := '';
end;

// True when the dashboard is closed (or the user gave up).
function WaitForApp(Interactive: Boolean): Boolean;
var
  Tries: Integer;
begin
  Result := True;
  Tries := 0;
  // An in-app update starts Setup and then exits: give it up to 30 s.
  while CheckForMutexes(AppMutexName) and (Tries < 60) and IsAppUpdate do
  begin
    Sleep(500);
    Tries := Tries + 1;
  end;
  while CheckForMutexes(AppMutexName) do
  begin
    if not Interactive then
    begin
      Result := False;
      Exit;
    end;
    if MsgBox('X-Haptic Bridge Toolkit is running.' + #13#10#13#10 +
              'Close it (tray icon > Exit), then click OK. Click Cancel to stop.',
              mbError, MB_OKCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

function InitializeSetup: Boolean;
begin
  Result := WaitForApp(not WizardSilent);
end;

function InitializeUninstall: Boolean;
begin
  Result := WaitForApp(not UninstallSilent);
end;

// Before files are replaced (upgrade/repair), stop bridge processes that run from the
// install folder. They can be orphaned when the dashboard was force-closed, and would
// otherwise trigger the "applications are using files" prompt. Other programs that are
// also called server.exe are never touched (path filter).
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  RC: Integer;
  Cmd: String;
begin
  Result := '';
  Cmd := '-NoProfile -NonInteractive -Command "Get-Process server,k5_writer -ErrorAction SilentlyContinue | ' +
         'Where-Object { $_.Path -like ''' + ExpandConstant('{app}') + '\*'' } | Stop-Process -Force"';
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), Cmd, '', SW_HIDE, ewWaitUntilTerminated, RC);
end;
