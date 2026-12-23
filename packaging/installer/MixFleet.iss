; MixFleet installer (Inno Setup 7).
; Built by packaging/build_installer.py, which passes the paths below with /D switches:
;   AppVersion, StageDir, OutDir, IconFile
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef StageDir
  #define StageDir "..\..\build\installer\stage"
#endif
#ifndef OutDir
  #define OutDir "..\..\dist"
#endif
#ifndef IconFile
  #define IconFile "..\assets\mixfleet.ico"
#endif

[Setup]
; Stable AppId: keep it unchanged across versions so upgrades and uninstall entries line up.
AppId={{7C1B9E3A-52F4-4C1D-9F27-2A6D8E4B10C5}
AppName=MixFleet
AppVersion={#AppVersion}
AppVerName=MixFleet {#AppVersion}
AppPublisher=MixFleet (MIT)
AppPublisherURL=https://github.com/John114514/MixFleet
AppSupportURL=https://github.com/John114514/MixFleet/issues
AppUpdatesURL=https://github.com/John114514/MixFleet/releases
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName=MixFleet
VersionInfoProductVersion={#AppVersion}
VersionInfoCompany=MixFleet (MIT)
VersionInfoDescription=MixFleet 安装程序
VersionInfoOriginalFileName=MixFleet-{#AppVersion}-win64-setup.exe

; Default: per-user install under %LOCALAPPDATA%\Programs\MixFleet (no admin prompt).
; `PrivilegesRequiredOverridesAllowed=dialog` lets the user pick "install for all users"
; (Program Files, needs admin); /ALLUSERS and /CURRENTUSER also work for silent installs.
DefaultDirName={autopf}\MixFleet
DefaultGroupName=MixFleet
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

OutputDir={#OutDir}
OutputBaseFilename=MixFleet-{#AppVersion}-win64-setup
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\MixFleet.exe
UninstallDisplayName=MixFleet
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
AllowNoIcons=yes
CloseApplications=yes
RestartApplications=no
SetupLogging=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
Source: "{#StageDir}\MixFleet.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\app.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\brand.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\publish-runtime.lock"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\NOTICE.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\mixfleet\*"; DestDir: "{app}\mixfleet"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\MixFleet"; Filename: "{app}\MixFleet.exe"; IconFilename: "{app}\MixFleet.exe"; Comment: "MixFleet — 批量混剪 × 多平台多账号发布"
Name: "{group}\{cm:UninstallProgram,MixFleet}"; Filename: "{uninstallexe}"; IconFilename: "{app}\MixFleet.exe"
Name: "{autodesktop}\MixFleet"; Filename: "{app}\MixFleet.exe"; Tasks: desktopicon; IconFilename: "{app}\MixFleet.exe"; Comment: "MixFleet — 批量混剪 × 多平台多账号发布"

[Run]
Filename: "{app}\MixFleet.exe"; Description: "{cm:LaunchProgram,MixFleet}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Chromium may leave empty directories behind when Windows still holds a handle during uninstall;
; remove the program trees explicitly. User data lives in %LOCALAPPDATA%\MixFleet and is not touched.
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\mixfleet"

[Code]
function OpenEventW(dwDesiredAccess: DWORD; bInheritHandle: Boolean; lpName: String): THandle;
  external 'OpenEventW@kernel32.dll stdcall';
function SetEvent(hEvent: THandle): BOOL;
  external 'SetEvent@kernel32.dll stdcall';
function CloseHandle(hObject: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

var
  DeleteUserData: Boolean;

procedure StopMixFleet();
var
  Ev: THandle;
begin
  { The launcher owns a session-scoped "quit" event (Local\MixFleet.App.Quit).
    Signalling it shuts down the UI, python and any ffmpeg inside the launcher's Job Object. }
  Ev := OpenEventW($0002, False, 'Local\MixFleet.App.Quit');
  if Ev <> 0 then
  begin
    SetEvent(Ev);
    CloseHandle(Ev);
    Sleep(1800);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopMixFleet();
  Result := '';
end;

function InitializeUninstall(): Boolean;
var
  DataDir: String;
begin
  DeleteUserData := False;
  StopMixFleet();
  DataDir := ExpandConstant('{localappdata}\MixFleet');
  if (not UninstallSilent) and DirExists(DataDir) then
  begin
    if MsgBox('是否同时删除 MixFleet 的本机用户数据？' + #13#10 + #13#10 +
              '数据目录：' + DataDir + #13#10 +
              '包含任务记录、设置、成片、预览与登录 Cookie。' + #13#10 + #13#10 +
              '选择「是」：卸载完成后一并删除这些数据。' + #13#10 +
              '选择「否」（默认，推荐）：保留数据，以后重新安装可继续使用。',
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DeleteUserData := True;
  end;
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if (CurUninstallStep = usPostUninstall) and DeleteUserData then
  begin
    DataDir := ExpandConstant('{localappdata}\MixFleet');
    DelTree(DataDir, True, True, True);
  end;
end;
