; 远程控制被控组件的安装包（ADR-030）：装一个系统服务，没有窗口、没有快捷方式。由 CC 桌面版静默运行（remote_control/component.py），
; 系统只问一次「是否允许」。编译：
;   ISCC.exe /DPublishDir=<编好的程序文件夹> /DOutputDir=<放哪> installer.iss
; 版本取同目录 VERSION（装好以后写进程序目录的 version.json，CC 据此知道装着哪一版）。
#define FileHandle FileOpen(AddBackslash(SourcePath) + "VERSION")
#define AppVersion Trim(FileRead(FileHandle))
#expr FileClose(FileHandle)
#ifndef PublishDir
  #error PublishDir is required
#endif
#ifndef OutputDir
  #define OutputDir "."
#endif

[Setup]
AppId={{5B6D0E53-3B0A-4C55-9C5E-6A0C6F2E7B41}
AppName=CC Remote Control
AppVersion={#AppVersion}
AppVerName=CC Remote Control
AppPublisher=Pearnly
; 目录固定：CC 按它认装没装、装的哪一版（service_pipe.program_dir）
DefaultDirName={commonpf64}\CC Remote Control
DisableDirPage=yes
UsePreviousAppDir=no
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableWelcomePage=yes
DisableFinishedPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; 上游用到的抓屏接口要 Windows 10 2004 起
MinVersion=10.0.19041
OutputDir={#OutputDir}
OutputBaseFilename=CC-Remote-Control-{#AppVersion}
SetupIconFile=..\assets\cc.ico
UninstallDisplayIcon={app}\CC-Remote-Control.exe
UninstallDisplayName=CC Remote Control
VersionInfoProductName=CC Remote Control
VersionInfoDescription=CC Remote Control
VersionInfoVersion={#AppVersion}
Compression=lzma2/max
SolidCompression=yes
CloseApplications=no
RestartApplications=no
ShowLanguageDialog=no
LanguageDetectionMethod=uilanguage

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "thai"; MessagesFile: "..\packaging\languages\Thai.isl"
Name: "chinesesimplified"; MessagesFile: "..\packaging\languages\ChineseSimplified.isl"
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[InstallDelete]
; 没装成的不留「已装」的记号；装成了最后一步才写
Type: files; Name: "{app}\version.json"
; 1.0.14 及以前的旧文件名（D-202）
Type: files; Name: "{app}\OpenUU.*"
Type: files; Name: "{app}\openuu_*.dll"
Type: files; Name: "{app}\LICENSE-OpenUU.txt"
Type: files; Name: "{commonpf64}\CC Remote Control Data\Logs\openuu*.log"

[Files]
Source: "{#PublishDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "THIRD-PARTY-LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion

[UninstallRun]
Filename: "{app}\CC-Remote-Control.exe"; Parameters: "--uninstall-service"; RunOnceId: "RemoveService"; Flags: runhidden waituntilterminated

[UninstallDelete]
Type: files; Name: "{app}\version.json"
; 组件自己的身份、配置与日志
Type: filesandordirs; Name: "{commonpf64}\CC Remote Control Data"

[Code]
const
  ServiceName = 'PearnlyRemoteControl';

var
  Failed: Boolean;

{ 只许放开给一个 Windows 用户：CC 把当前用户的 SID 交过来（提权以后的「当前用户」可能是另一个管理员账号）。 }
function AllowedSid: String;
begin
  Result := ExpandConstant('{param:ALLOWSID|}');
end;

function InitializeSetup: Boolean;
var
  I: Integer;
begin
  Result := (Pos('S-1-', AllowedSid) = 1) and (Length(AllowedSid) < 190);
  for I := 5 to Length(AllowedSid) do
    if Pos(AllowedSid[I], '0123456789-') = 0 then
      Result := False;
  if not Result then
    Log('ALLOWSID is missing or not a SID');
end;

{ 有没有程序还占着这个文件：以独占写的方式试开。正在运行的程序也能改名，所以改名试不出来（D-202 审查）。 }
function InUse(const Name: String): Boolean;
var
  Stream: TFileStream;
begin
  Result := False;
  if not FileExists(Name) then
    Exit;
  try
    Stream := TFileStream.Create(Name, fmOpenReadWrite or fmShareExclusive);
    Stream.Free;
  except
    Result := True;
  end;
end;

{ 更新时先停服务，等程序文件放开；最多等 20 秒，还占着就停在这里，不装一半。1.0.14 及以前的文件名不同，也要等，放开了才删得掉。 }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code, Waited: Integer;
  App: String;
begin
  Result := '';
  App := ExpandConstant('{app}');
  if not (FileExists(App + '\CC-Remote-Control.exe') or FileExists(App + '\OpenUU.exe')) then
    Exit;
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop ' + ServiceName, '', SW_HIDE, ewWaitUntilTerminated, Code);
  Waited := 0;
  while InUse(App + '\CC-Remote-Control.exe') or InUse(App + '\cc_remote_core.dll') or
        InUse(App + '\OpenUU.exe') or InUse(App + '\openuu_core.dll') do
  begin
    if Waited >= 20000 then
    begin
      { 没装成：把停掉的服务开回来，原来那版照旧能用 }
      Exec(ExpandConstant('{sys}\sc.exe'), 'start ' + ServiceName, '', SW_HIDE, ewWaitUntilTerminated, Code);
      Result := 'CC Remote Control is still running.';
      Exit;
    end;
    Sleep(500);
    Waited := Waited + 500;
  end;
end;

procedure Firewall(const Action: String);
var
  Code: Integer;
  Rule: String;
begin
  Rule := 'advfirewall firewall ' + Action + ' rule name="CC Remote Control" dir=in';
  if Action = 'add' then
    Rule := Rule + ' action=allow protocol=UDP profile=any program="' + ExpandConstant('{app}\CC-Remote-Control.exe') + '"';
  if not Exec(ExpandConstant('{sys}\netsh.exe'), Rule, '', SW_HIDE, ewWaitUntilTerminated, Code) or ((Code <> 0) and (Action = 'add')) then
    Log('Firewall rule not changed: ' + Action);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    Firewall('delete');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  if CurStep <> ssPostInstall then
    Exit;
  Failed := not Exec(ExpandConstant('{app}\CC-Remote-Control.exe'), '--install-service --allow-user ' + AllowedSid, '', SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0);
  if Failed then
    Log('The service was not installed')
  else
  begin
    { 直连要电脑收得进手机的包：浏览器不说自己的内网地址，电脑没法先发，防火墙会挡掉。只放行这个程序的 UDP。 }
    Firewall('delete');
    Firewall('add');
    SaveStringToFile(ExpandConstant('{app}\version.json'), '{"version": "{#AppVersion}"}', False);
  end;
end;

{ 服务没装上：退出码不是 0，CC 据此说「安装失败」。 }
function GetCustomSetupExitCode: Integer;
begin
  Result := 0;
  if Failed then
    Result := 10;
end;
