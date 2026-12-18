#define MyAppName "StreamDrop Miner"
#ifndef MyAppVersion
  #define MyAppVersion "3.0.0"
#endif
#define MyAppPublisher "BlameTheDNS"
#define MyAppExeName "KickDropsMiner.WinUI.exe"
#ifndef SourceDir
  #define SourceDir "..\build\release\StreamDropMiner_v" + MyAppVersion
#endif

[Setup]
AppId={{7D3A4BB1-DAB1-4E3E-BF78-70D87DBF2F5D}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\StreamDrop Miner
DefaultGroupName=StreamDrop Miner
UsePreviousGroup=no
DisableProgramGroupPage=yes
OutputDir=..\build\release
OutputBaseFilename=StreamDropMiner_v{#MyAppVersion}_Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UsePreviousAppDir=yes
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion

[InstallDelete]
Type: filesandordirs; Name: "{app}\Pages"
; Since 2.2 the backend is bundled; remove the old Python sources.
; {app}\utils is kept: versions before 2.2 stored accounts and cookies there,
; and the app copies them to %LOCALAPPDATA%\KickDropsMiner on first start.
Type: filesandordirs; Name: "{app}\core"
Type: filesandordirs; Name: "{app}\python_libs"
Type: filesandordirs; Name: "{app}\ui"
Type: filesandordirs; Name: "{app}\backend"
Type: files; Name: "{app}\winui_bridge.py"
Type: files; Name: "{app}\main.py"
Type: files; Name: "{app}\run.bat"
Type: filesandordirs; Name: "{app}\locales"
; Since 2.9.1 the app is called StreamDrop Miner: remove the old shortcuts.
Type: filesandordirs; Name: "{autoprograms}\Kick Drop Miner"
Type: files; Name: "{autoprograms}\Kick Drop Miner.lnk"
Type: files; Name: "{autodesktop}\Kick Drop Miner.lnk"

[Icons]
Name: "{group}\StreamDrop Miner"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\Assets\AppIcon.ico"
Name: "{autodesktop}\StreamDrop Miner"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\Assets\AppIcon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,StreamDrop Miner}"; Flags: nowait postinstall skipifsilent

[Code]
var
  PreviousVersion: String;

function FindPreviousVersion(var Version: String): Boolean;
var
  UninstallKey: String;
begin
  UninstallKey := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{7D3A4BB1-DAB1-4E3E-BF78-70D87DBF2F5D}_is1';
  Result := RegQueryStringValue(HKCU, UninstallKey, 'DisplayVersion', Version);
  if not Result then
    Result := RegQueryStringValue(HKLM, UninstallKey, 'DisplayVersion', Version);
end;

// The backend runs without a window, so the "close applications" step cannot
// stop it. Stop the app and its Chrome windows before files are replaced.
procedure StopRunningApp(const ImageName: String);
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM "' + ImageName + '"', '', SW_HIDE,
    ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningApp('{#MyAppExeName}');
  StopRunningApp('kdm-backend.exe');
  Sleep(1500);
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopRunningApp('{#MyAppExeName}');
  StopRunningApp('kdm-backend.exe');
  Sleep(1500);
  Result := True;
end;

procedure InitializeWizard();
begin
  if FindPreviousVersion(PreviousVersion) then
  begin
    WizardForm.Caption := 'Update StreamDrop Miner';
    WizardForm.WelcomeLabel1.Caption := 'Update StreamDrop Miner';
    WizardForm.WelcomeLabel2.Caption :=
      'Version ' + PreviousVersion + ' is already installed.' + #13#10 + #13#10 +
      'Setup will update it to version {#MyAppVersion}. Kick Drop Miner is now called StreamDrop Miner; your accounts, drops, settings and cookies are kept.';
    WizardForm.NextButton.Caption := '&Update';
  end;
end;
