; GoldPulse Inno Setup installer script (Windows x64).
#ifndef Version
  #define Version "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist-portable-v0.0.0\GoldPulse"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{8F04D3F4-5F7E-4C6B-9B6D-3B9A0E7D6E21}
AppName=GoldPulse
AppVersion={#Version}
AppPublisher=likanchen
AppPublisherURL=https://github.com/likanchen/gold-pulse
AppSupportURL=https://github.com/likanchen/gold-pulse/issues
DefaultDirName={localappdata}\Programs\GoldPulse
DefaultGroupName=GoldPulse
DisableProgramGroupPage=yes
OutputDir={#OutputDir}
OutputBaseFilename=GoldPulse-Setup-v{#Version}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
UninstallDisplayIcon={app}\GoldPulse.exe
SetupIconFile=..\assets\goldpulse.ico

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式 / Create desktop shortcut"; GroupDescription: "附加任务："; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\GoldPulse"; Filename: "{app}\GoldPulse.exe"
Name: "{autodesktop}\GoldPulse"; Filename: "{app}\GoldPulse.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\GoldPulse.exe"; Description: "启动 GoldPulse"; Flags: nowait postinstall skipifsilent

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  // 关闭正在运行的旧版/便携版 GoldPulse，避免单实例锁和文件占用。
  Exec('taskkill.exe', '/IM GoldPulse.exe /F /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  OldValue: String;
begin
  if CurStep = ssInstall then
  begin
    // 如果旧的便携版写入了开机自启，移除指向旧路径的启动项；用户可在设置中重新开启。
    if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'GoldPulse', OldValue) then
    begin
      if Pos(LowerCase(ExpandConstant('{app}\GoldPulse.exe')), LowerCase(OldValue)) = 0 then
        RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'GoldPulse');
    end;
  end;
end;
