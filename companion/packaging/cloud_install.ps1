# 云端 Express 主机上安装 CC 云端精简包并做一次设备配对（docs/work/2026-11-16-express-cloud-install-command.md）。
#
# 桥（客户自己的 CC 电脑）把本脚本、CC-Cloud.zip、cloud.json 一起放进隧道盘的 cc\ 目录。用户在云端开始菜单的 PowerShell 里打一行：
#   powershell -NoProfile -ExecutionPolicy Bypass -File \\tsclient\Z\cc\cloud_install.ps1 -Token XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX
# （-ExecutionPolicy Bypass 只作用于这一个 powershell 进程；本脚本不调 Set-ExecutionPolicy。）
#
# 做的事：
#   1. 每次都把同目录的 CC-Cloud.zip 先拷到 %LOCALAPPDATA%\Pearnly\CC-Cloud\ 再算 SHA-256，必须等于同目录 cloud.json 的 sha256；
#      不等就打一行结果、以非 0 退出：不解压、不运行、不建快捷方式；
#   2. 解压到 %LOCALAPPDATA%\Pearnly\CC-Cloud\<版本>（同版本目录已有 companion.exe 就不重解压）；
#   3. 启动一次 companion.exe --cloud --pair <令牌>，按退出码打印一行结果；
#   4. 配对成功（退出码 0）才在本用户「启动」文件夹建快捷方式 CC.lnk：companion.exe --cloud（不带令牌），再启动一次
#      companion.exe --cloud（带 -Logoff 时不起，改为注销本会话，见下）；配对失败不留快捷方式（之前安装建的、指向上面目录的 CC.lnk 删掉）。
# 不做的事：不要管理员、不改系统设置与执行策略、不写注册表、不碰上面两个目录与隧道 ctl\install-hello 以外的地方；
#   本脚本不建计划任务：云端 CC 起来后自己给本账号建一条「Pearnly CC (<域>-<用户>)」（重连时打开 CC.lnk，cloud_link/cloud_task.py，
#   用户 12-26 同意），在 CC 里「移除」连接时删；这里只在配对失败、删掉快捷方式时一并删它；
#   令牌不写进任何文件、快捷方式、日志，不回显；不模拟键鼠、不点系统对话框。
[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$Token, [switch]$Logoff)

$ErrorActionPreference = 'Stop'

# -Logoff（11-30，只有桥自动装时的「安装连接」带它）：本脚本就是这个会话的启动程序，结束时注销本会话（成功、失败、出错都注销），
# 不在这个会话里起 CC（否则它留在一个断开后够不到隧道的会话里）；之后桥的平常连接新登录一次，由启动文件夹的 CC.lnk 拉起云端 CC。
# 人手动粘贴的命令不带它：照旧在当前桌面里起 CC，不注销。
#
# 注销前的护栏（11-30 主会话：绝不能注销用户的工作会话）：「启动程序只在新建会话里执行」是前提，但服务商配置不同、万一在重连回的
# 旧会话里也跑了，注销就会关掉别人的活。所以注销前先自证这是安装连接刚新建的会话，两条都满足才注销：
#   1. 本会话是刚登录的：本会话里读得到开始时刻的进程，最早的一个不早于本脚本开始前 2 分钟。依据：11-30 真机安装会话 630 从登录到
#      脚本第一次动作 16.6 秒；重连回的旧会话（例如 19:32 那轮留下的 628、用户自己的桌面）最早的进程是几分钟到几小时前起的。
#      只比云端主机自己的时钟，不用桥那边生成令牌的时刻（两台电脑的时钟可能差几分钟）；
#   2. 本会话里没有 ExpressI / Express / EXCEL / WINWORD 等业务程序。
# 有没有 explorer 不作判据：11-30 真机这台 TSplus 主机带启动程序的新会话（630）里也起了外壳。
# 任一条不满足：不注销、也不在本会话里起 CC（重连回的会话之后未必是桥平常连接拿到的那个，起了会多一份够不到隧道的 CC），
# 在隧道 ctl\install-done 写 kept；桥据此回平常连接并提示需先注销云端登录（注销后新登录，CC.lnk 拉起云端 CC）。注销时写 logoff。
$scriptStarted = (Get-Process -Id $PID).StartTime
function Test-FreshInstallSession($Procs, [datetime]$Started) {
    $busy = @('ExpressI', 'Express', 'EXCEL', 'WINWORD')
    if (@($Procs | Where-Object { $busy -contains $_.ProcessName }).Count -gt 0) { return $false }
    $times = @($Procs | ForEach-Object { try { $_.StartTime } catch { $null } } | Where-Object { $_ })
    if ($times.Count -eq 0) { return $false }
    $oldest = ($times | Measure-Object -Minimum).Minimum
    # 服务商在会话起来几秒内自动开的 ExpressI-Cloud 不算（12-27 真机，D-162）；晚于 60 秒开的、读不到开始时刻的算有人在用
    $later = @($Procs | Where-Object { $_.ProcessName -like 'ExpressI*' } | Where-Object {
        $at = try { $_.StartTime } catch { $null }
        (-not $at) -or (($at - $oldest).TotalSeconds -gt 60) })
    if ($later.Count -gt 0) { return $false }
    return (($Started - $oldest).TotalMinutes -le 2)
}
function Get-SessionProcesses {
    try {
        $sid = (Get-Process -Id $PID).SessionId
        return @(Get-Process | Where-Object { $_.SessionId -eq $sid })
    }
    catch { return @() }
}
$script:freshSession = $false
if ($Logoff) { $script:freshSession = Test-FreshInstallSession (Get-SessionProcesses) $scriptStarted }
function Write-Done([string]$What) {
    try { [System.IO.File]::WriteAllText((Join-Path (Join-Path (Split-Path -Parent $PSScriptRoot) 'ctl') 'install-done'), $What) } catch { }
}
function Close-Session([string]$Outcome = '') {
    if ($Logoff -and $script:freshSession) {
        if (-not $Outcome) { $Outcome = 'logoff' }
        Write-Done $Outcome
        # 写明会话号：装到一半断线时会话是断开状态，不带会话号的 logoff.exe 返回 0 却不生效（12-23 真机，同 cloud_self 移除后的注销）
        try { & (Join-Path $env:SystemRoot 'System32\logoff.exe') (Get-Process -Id $PID).SessionId; if ($LASTEXITCODE -ne 0) { throw 'logoff' } } catch { & (Join-Path $env:SystemRoot 'System32\shutdown.exe') /l }
    }
    elseif ($Logoff) {
        if (-not $Outcome) { $Outcome = 'kept' }
        Write-Done $Outcome
    }
}
# 自动安装（-Logoff）时，本用户已经有一份我们装的云端 CC 在跑（任何会话里）：不重新配对、不动快捷方式，写 running 收尾
# （11-30：桥误判首装、服务商又给同一账号新建了会话时，重新配对会重写同一 Windows 用户凭据里的设备密钥，可能让正在跑的那份失效）。
# 人手动粘贴的命令（不带 -Logoff）不拦：那是人明确要重装（例如设备密钥被吊销后补装）。只读进程列表，不碰任何进程。
function Test-CloudCcRunning($Procs, [string]$Base) {
    $prefix = $Base.TrimEnd('\') + '\'
    foreach ($p in @($Procs)) {
        if ($p.ProcessName -ne 'companion') { continue }
        $path = ''
        try { $path = [string]$p.Path } catch { }   # 读不到路径（别的会话、权限）就当不是
        if ($path -and $path.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}
# 删本账号那条重连拉起的计划任务（名字、标记同 cloud_link/cloud_task.py）：不是我们的不碰，删不了不挡
function Remove-ConnectTask {
    try {
        $name = 'Pearnly CC (' + [Security.Principal.WindowsIdentity]::GetCurrent().Name.Replace('\', '-') + ')'
        $service = New-Object -ComObject Schedule.Service
        $service.Connect()
        $folder = $service.GetFolder('\')
        $task = $folder.GetTask($name)
        if (([string]$task.Definition.RegistrationInfo.Description).Contains('pearnly-cc-cloud-task v1')) { $folder.DeleteTask($name, 0) }
    }
    catch { }
}
trap { Close-Session; break }

# 结果行按云端主机的界面语言（泰 / 中 / 日，其余英文）；中文与原来相同
$messages = @{
    missing   = @{ zh = '缺少安装文件'; th = 'ไม่มีไฟล์ติดตั้ง'; en = 'Installation files missing'; ja = 'インストールファイルがありません' }
    invalid   = @{ zh = '安装文件无效'; th = 'ไฟล์ติดตั้งไม่ถูกต้อง'; en = 'Invalid installation files'; ja = 'インストールファイルが無効です' }
    token     = @{ zh = '令牌有误'; th = 'โทเค็นไม่ถูกต้อง'; en = 'Invalid token'; ja = 'トークンが正しくありません' }
    checksum  = @{ zh = '校验值不符，未安装'; th = 'ค่าตรวจสอบไม่ตรงกัน ไม่ได้ติดตั้ง'; en = 'Checksum mismatch, not installed'; ja = 'チェックサムが一致しないため、インストールしていません' }
    paired    = @{ zh = '配对完成'; th = 'จับคู่เสร็จแล้ว'; en = 'Pairing complete'; ja = 'ペアリングが完了しました' }
    no_drive  = @{ zh = '未找到隧道盘'; th = 'ไม่พบไดรฟ์อุโมงค์'; en = 'Tunnel drive not found'; ja = 'トンネルドライブが見つかりません' }
    no_host   = @{ zh = '缺少主机信息'; th = 'ไม่มีข้อมูลโฮสต์'; en = 'Host information missing'; ja = 'ホスト情報がありません' }
    timed_out = @{ zh = '配对超时'; th = 'จับคู่หมดเวลา'; en = 'Pairing timed out'; ja = 'ペアリングがタイムアウトしました' }
    rejected  = @{ zh = '配对被拒绝'; th = 'การจับคู่ถูกปฏิเสธ'; en = 'Pairing rejected'; ja = 'ペアリングが拒否されました' }
    failed    = @{ zh = '配对失败'; th = 'จับคู่ไม่สำเร็จ'; en = 'Pairing failed'; ja = 'ペアリングに失敗しました' }
}
$lang = (Get-UICulture).TwoLetterISOLanguageName
if (@('zh', 'th', 'ja') -notcontains $lang) { $lang = 'en' }

function Stop-With([string]$Key, [int]$Code) {
    Write-Host $messages[$Key][$lang]
    Close-Session
    exit $Code
}

$here = $PSScriptRoot
# 握手（11-30）：一开始就在隧道 ctl\ 留一个文件，桥据此知道「连接时启动程序」跑起来了（没跑多半是重连回了已断开的旧会话，
# 要人去云端注销一次）；写不进去不影响安装
try { [System.IO.File]::WriteAllText((Join-Path (Join-Path (Split-Path -Parent $here) 'ctl') 'install-hello'), "1") } catch { }
$zipSource = Join-Path $here 'CC-Cloud.zip'
$manifestPath = Join-Path $here 'cloud.json'
if (-not (Test-Path -LiteralPath $zipSource) -or -not (Test-Path -LiteralPath $manifestPath)) {
    Stop-With 'missing' 10
}

$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
$version = [string]$manifest.version
$expected = ([string]$manifest.sha256).ToLowerInvariant()
if ($version -notmatch '^\d+(\.\d+){2,3}$' -or $expected -notmatch '^[0-9a-f]{64}$') {
    Stop-With 'invalid' 10
}

$cleanToken = ($Token -replace '[\s]', '')
if ($cleanToken -notmatch '^[0-9A-Za-z\-]{20,60}$') {
    Stop-With 'token' 5
}

$base = Join-Path $env:LOCALAPPDATA 'Pearnly\CC-Cloud'
if ($Logoff -and (Test-CloudCcRunning (Get-Process -Name companion -ErrorAction SilentlyContinue) $base)) {
    Close-Session 'running'
    exit 0
}
$dest = Join-Path $base $version
$exe = Join-Path $dest 'companion.exe'
New-Item -ItemType Directory -Path $base -Force | Out-Null
# 我们的标记文件（断开时云端那份 CC 只删带这个标记的目录：cloud_link/cloud_self.py 的 MARKER / MARKER_TEXT）
[System.IO.File]::WriteAllText((Join-Path $base '.pearnly-cc-cloud'), "pearnly-cc-cloud v1`n")

# 每次都先拷到本机再校验：校验不对立刻退出（不解压、不运行、不建快捷方式）；解压用同一份文件
$localZip = Join-Path $base ('CC-Cloud-' + [guid]::NewGuid().ToString('N') + '.zip')
$staging = Join-Path $base ($version + '.partial-' + [guid]::NewGuid().ToString('N'))
try {
    Copy-Item -LiteralPath $zipSource -Destination $localZip -Force
    $actual = (Get-FileHash -LiteralPath $localZip -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $expected) {
        Remove-Item -LiteralPath $localZip -Force
        Stop-With 'checksum' 11
    }
    if (-not (Test-Path -LiteralPath $exe)) {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($localZip, $staging)
        if (-not (Test-Path -LiteralPath (Join-Path $staging 'companion.exe'))) {
            Stop-With 'invalid' 10
        }
        if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
        Move-Item -LiteralPath $staging -Destination $dest
    }
}
finally {
    if (Test-Path -LiteralPath $localZip) { Remove-Item -LiteralPath $localZip -Force }
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
}

$startup = [Environment]::GetFolderPath('Startup')
$linkPath = Join-Path $startup 'CC.lnk'

# 配对：令牌只在这个子进程的参数里出现一次；结果看退出码（cloud_link/cloud_side.py 的 EXIT_*）
# 隧道根 = 本脚本所在的 cc\ 的上一级（\\tsclient\<盘>）：直接交给配对，不靠枚举（会话里 \\tsclient 这一级列不出来）
$tunnelRoot = Split-Path -Parent $here
$pairing = Start-Process -FilePath $exe -ArgumentList @('--cloud', '--pair', $cleanToken, '--tunnel', $tunnelRoot) -WorkingDirectory $dest -PassThru
$Token = ''
$cleanToken = ''
if ($pairing.WaitForExit(150000)) {
    $code = $pairing.ExitCode
}
else {
    Stop-Process -Id $pairing.Id -Force
    $code = 6
}
$lines = @{
    0 = 'paired'
    3 = 'no_drive'
    4 = 'no_host'
    5 = 'token'
    6 = 'timed_out'
    7 = 'rejected'
}
$line = if ($lines.ContainsKey($code)) { $lines[$code] } else { 'failed' }
if ($code -ne 0) {
    # 配对失败：不留快捷方式；之前安装建的（指向 %LOCALAPPDATA%\Pearnly\CC-Cloud 下）删掉，别人的不碰
    if (Test-Path -LiteralPath $linkPath) {
        $shell = New-Object -ComObject WScript.Shell
        $old = $shell.CreateShortcut($linkPath)
        $oldTarget = [string]$old.TargetPath
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($old)
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
        if ($oldTarget.StartsWith($base + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
            Remove-ConnectTask
            Remove-Item -LiteralPath $linkPath -Force
        }
    }
    Stop-With $line $code
}

# 配对成功才建开机（登录）自启：只带 --cloud
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($linkPath)
$link.TargetPath = $exe
$link.Arguments = '--cloud'
$link.WorkingDirectory = $dest
$link.Save()
[void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($link)
[void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
if (-not $Logoff) {
    # 人手动装：在当前桌面里起 CC（带 -Logoff 时不起：新建的安装会话随后注销，不是新建的会话见上面护栏说明）
    Start-Process -FilePath $exe -ArgumentList @('--cloud') -WorkingDirectory $dest | Out-Null
}
Stop-With $line $code
