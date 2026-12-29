#!/usr/bin/env python3
"""把我们的改动套到 OpenUU 源码上（远程控制被控组件，ADR-030）。

    python3 companion/remote-host/apply.py <OpenUU 源码目录>

源码必须是 README 里写的那个标记。每处改动按原文找、只许对上一次，对不上就停：换新标记时逐条重看，不会悄悄漏掉一条。
"""
import pathlib
import shutil
import sys

TAG = "0.13.0"
APP = "apps/windows/OpenUUApp/"
CHANGES = {
    # ── 名字：服务、管道、事件、数据目录都用我们自己的，和用户自己装的 OpenUU 互不相干 ──
    APP + "Service/ServicePathsAndConfig.cs": [
        ('ServiceName = "OpenUUService"', 'ServiceName = "PearnlyRemoteControl"'),
        ('ServiceDisplayName = "OpenUU Remote Desktop Host Service"', 'ServiceDisplayName = "CC Remote Control"'),
        ('"Provides unattended remote access, Windows lock screen unlock (Winlogon), and UAC secure desktop control for OpenUU."',
         '"Lets a phone linked in CC view and control this computer."'),
        ('PipeName = "OpenUU.HostService.v1"', 'PipeName = "Pearnly.RemoteHost.v1"'),
        (r'@"Global\OpenUU.ServiceHost.Stop.v1"', r'@"Global\Pearnly.RemoteHost.Stop.v1"'),
        (r'@"Global\OpenUU.Service.TriggerSAS.v1"', r'@"Global\Pearnly.RemoteHost.TriggerSAS.v1"'),
        # 配置（连接密码、许可的用户）放在 Program Files 里、和程序目录并排：ProgramData 谁都能建目录，装之前先建好的人能留着自己的权限、读到密码。
        # 不放程序目录里面：安装时会把那里的子目录改成人人可读
        ("Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData);", "Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);"),
        (r'Environment.GetEnvironmentVariable("ProgramData") ?? @"C:\ProgramData";', r'@"C:\Program Files";'),
        ('return Path.Combine(baseDir, "OpenUU");', 'return Path.Combine(baseDir, "CC Remote Control Data");'),
        # 权限从头写、所有者定成管理员组，写不成就抛：不许带着别人能读的权限往下走
        ("        try\n        {\n            var dirInfo = new DirectoryInfo(ProgramDataConfigDir);\n            var sec = dirInfo.GetAccessControl();\n",
         "        {\n            var dirInfo = new DirectoryInfo(ProgramDataConfigDir);\n"
         "            if ((dirInfo.Attributes & FileAttributes.ReparsePoint) != 0) throw new IOException(\"The data folder is a link.\");\n"
         "            var sec = new DirectorySecurity();\n            sec.SetOwner(new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null));\n"),
        ("            dirInfo.SetAccessControl(sec);\n        }\n        catch\n        {\n            // Keep existing ACL if running without privilege to rewrite security descriptors.\n        }\n",
         "            dirInfo.SetAccessControl(sec);\n        }\n"),
        # 平时停着，CC 要开才开；不把电脑的声音、通知发到手机
        ("public bool AutoStartHost { get; set; } = true;\n    public ushort HostPort { get; set; } = 39481;",
         "public bool AutoStartHost { get; set; } = false;\n    public ushort HostPort { get; set; } = 39481;"),
        ("public bool RemoteAudioEnabled { get; set; } = true;", "public bool RemoteAudioEnabled { get; set; } = false;"),
        ("public bool MuteHostAudioDuringRemote { get; set; } = true;", "public bool MuteHostAudioDuringRemote { get; set; } = false;"),
        ("public bool NotificationSyncEnabled { get; set; } = true;", "public bool NotificationSyncEnabled { get; set; } = false;"),
        # 不搬用户自己那份 OpenUU 的身份与密码
        ("        EnsureProgramDataDirectories();\n\n        string userDir = !string.IsNullOrWhiteSpace(explicitUserConfigDir)",
         "        EnsureProgramDataDirectories();\n        if (string.IsNullOrWhiteSpace(explicitUserConfigDir)) return;\n\n        string userDir = !string.IsNullOrWhiteSpace(explicitUserConfigDir)"),
        ("    public static string ServiceSupervisorLogPath =>",
         "    /// <summary>The Windows users (besides SYSTEM and administrators) who may use the pipe, one SID a line; the installer adds whoever turned it on.</summary>\n"
         "    public static string AllowedUserPath => Path.Combine(ProgramDataConfigDir, \"allowed_user.txt\");\n"
         "    public static string PreviousSasPolicyPath => Path.Combine(ProgramDataConfigDir, \"previous_sas_policy.txt\");\n\n"
         "    public static List<SecurityIdentifier> AllowedUsers()\n    {\n        var found = new List<SecurityIdentifier>();\n        try\n        {\n            foreach (string line in File.ReadAllLines(AllowedUserPath))\n                if (line.Trim() is { Length: > 0 } sid) found.Add(new SecurityIdentifier(sid));\n        }\n        catch\n        {\n        }\n        return found;\n    }\n\n"
         "    public static string ServiceSupervisorLogPath =>"),
    ],
    # ── 管道：另放开给安装它的那个 Windows 用户，只许几条命令 ──
    APP + "Service/ServiceHostWorker.cs": [
        ("            PipeAccessRights.ReadWrite,\n            AccessControlType.Allow\n        ));\n        return sec;",
         "            PipeAccessRights.ReadWrite,\n            AccessControlType.Allow\n        ));\n"
         "        foreach (var user in OpenUUServiceConstants.AllowedUsers())\n"
         "            sec.AddAccessRule(new PipeAccessRule(user, PipeAccessRights.ReadWrite, AccessControlType.Allow));\n"
         "        // Never over the network, whoever asks.\n"
         "        sec.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null), PipeAccessRights.FullControl, AccessControlType.Deny));\n"
         "        return sec;"),
        ("    private void HandlePipeClient(NamedPipeServerStream pipe, CancellationToken ct)\n    {",
         "    private static readonly HashSet<string> LimitedCommands = new(StringComparer.Ordinal)\n"
         "        { \"get_status\", \"start_host\", \"stop_host\", \"regenerate_pin\", \"update_config\" };\n\n"
         "    /// <summary>\n    /// Administrators and SYSTEM may send anything; the allowed user only what CC needs; anyone else nothing, whatever the pipe let in:\n"
         "    /// a pipe of this name made before the service started keeps the access rules of whoever made it (D-195).\n    /// </summary>\n"
         "    private static bool MaySend(NamedPipeServerStream pipe, string? cmd)\n    {\n"
         "        bool limited = LimitedCommands.Contains((cmd ?? \"\").Trim().ToLowerInvariant());\n"
         "        var allowed = limited ? OpenUUServiceConstants.AllowedUsers() : new List<SecurityIdentifier>();\n"
         "        bool may = false;\n"
         "        try\n        {\n            pipe.RunAsClient(() =>\n            {\n                using var id = WindowsIdentity.GetCurrent();\n"
         "                may = id.IsSystem || new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator) || (id.User is { } user && allowed.Contains(user));\n            });\n        }\n"
         "        catch\n        {\n            return false;\n        }\n        return may;\n    }\n\n"
         "    /// <summary>Is this pipe the service's own? One made earlier by someone else under the same name belongs to them, not to SYSTEM or administrators.</summary>\n"
         "    private static bool IsOurs(NamedPipeServerStream pipe)\n    {\n"
         "        return pipe.GetAccessControl().GetOwner(typeof(SecurityIdentifier)) is SecurityIdentifier owner\n"
         "            && (owner.IsWellKnown(WellKnownSidType.LocalSystemSid) || owner.IsWellKnown(WellKnownSidType.BuiltinAdministratorsSid));\n    }\n\n"
         "    private void HandlePipeClient(NamedPipeServerStream pipe, CancellationToken ct)\n    {"),
        ("                server.WaitForConnectionAsync(ct).GetAwaiter().GetResult();\n",
         "                if (!IsOurs(server))\n                {\n"
         "                    if (!taken) OpenUUServiceConstants.AppendSupervisorLog(\"The pipe name is taken by another program; not listening.\");\n"
         "                    taken = true;\n"
         "                    server.Dispose();\n                    server = null;\n                    Thread.Sleep(2000);\n                    continue;\n                }\n"
         "                if (taken) OpenUUServiceConstants.AppendSupervisorLog(\"The pipe name is free again; listening.\");\n                taken = false;\n\n"
         "                server.WaitForConnectionAsync(ct).GetAwaiter().GetResult();\n"),
        ("        var pipeSecurity = BuildPipeSecurity();\n", "        var pipeSecurity = BuildPipeSecurity();\n        bool taken = false;\n"),
        # 剪贴板只外发文字：图片、文件这两条路关死，判断那头再怎么变也发不出去
        ("            if (_isHostRunning) _hostBridge.SendClipboardImage(hash, mime, data);\n", "            _ = data; // Pearnly: only text leaves this computer\n"),
        ("            if (!_isHostRunning) return;\n            foreach (var p in paths)\n                _hostBridge.SendFileBlob(0, 0, 0, p);\n", "            _ = paths; // Pearnly: only text leaves this computer\n"),
        # 手机点了「重启」：开机后不等有人登录，先开着接回来（power.cs）；CC 一来问就照平时的规矩
        ("        if (_cfg.AutoStartHost)\n", "        _resume = Pearnly.RestartPass.Take(OpenUUServiceConstants.ProgramDataConfigDir, DateTime.UtcNow, Environment.TickCount64);\n"
         "        if (_resume is { } resume)\n        {\n            OpenUUServiceConstants.AppendSupervisorLog(\"Restart asked by the phone: open before sign-in for that phone, once.\");\n"
         "            _dispatcher.BeginInvoke(() => StartHostInternal(_cfg.HostPort, resume.Pin));\n        }\n        else if (_cfg.AutoStartHost)\n"),
        ("    private void StopHostInternal()\n    {\n", "    /// <summary>Pearnly: the way in after a restart is over; its password is worthless from here on.</summary>\n"
         "    private void EndResume(string why)\n    {\n        if (_resume == null) return;\n        _resume = null;\n        StopHostInternal();\n"
         "        _cfg.HostPin = _hostBridge.GenerateAccessCode(true);\n        ServiceHostConfigStore.Save(_configPath, _cfg);\n        _hostBridge.RevokeAllInboundTrust();\n"
         "        OpenUUServiceConstants.AppendSupervisorLog($\"Restart asked by the phone: closed ({why}).\");\n    }\n\n    private void StopHostInternal()\n    {\n"),
        # CC 不在了（退出、崩溃、被结束）就自己停：CC 开着被控时每 2 秒来问一次，半分钟没人问就没人看得见、也断不开这部手机了
        ("    private bool _isHostRunning;\n", "    private bool _isHostRunning;\n    private long _lastAskedTickMs = Environment.TickCount64;\n    private Pearnly.RestartPass? _resume;\n"),
        ("    private ServiceIpcResponse ProcessIpcRequestOnDispatcher(ServiceIpcRequest req)\n    {\n",
         "    private ServiceIpcResponse ProcessIpcRequestOnDispatcher(ServiceIpcRequest req)\n    {\n        _lastAskedTickMs = Environment.TickCount64;\n        EndResume(\"CC is running\");\n"),
        ("            (_, _) => RefreshIdentitySnapshot(),\n            _dispatcher\n",
         "            (_, _) =>\n            {\n                if (_resume?.Over(Environment.TickCount64) is { } why) EndResume(why);\n                if (Pearnly.RestartPass.DropStale(OpenUUServiceConstants.ProgramDataConfigDir, DateTime.UtcNow))\n                    OpenUUServiceConstants.AppendSupervisorLog(\"Restart asked by the phone: called off.\");\n                if (_isHostRunning && _resume == null && Environment.TickCount64 - _lastAskedTickMs > 30_000)\n                {\n"
         "                    OpenUULogger.Shared.Info(\"SERVICE\", \"CC is gone; host stopped.\");\n                    StopHostInternal();\n                }\n"
         "                RefreshIdentitySnapshot();\n            },\n            _dispatcher\n"),
        # 换密码 = 这部手机的这一次到此为止（电脑上断开、解绑、停用、又开了新的一次）：它留的重启接力一起作废
        ("                    string newPin = _hostBridge.GenerateAccessCode(req.Strong == true);\n",
         "                    Pearnly.RestartPass.Drop(OpenUUServiceConstants.ProgramDataConfigDir);\n                    string newPin = _hostBridge.GenerateAccessCode(req.Strong == true);\n"),
        # 手机切到后台时只停画面、连接留着（传着的文件不断）：连着就算有人，CC 才不会当成走了去关
        ("    private int _activeStreamCount;\n", "    private int _activeStreamCount;\n    private bool _phoneConnected;\n"),
        ("                    _mobileViewport.CancelDisconnectGrace();\n", "                    _phoneConnected = true;\n                    if (_resume != null)\n                    {\n                        _resume.Connected();\n                        OpenUUServiceConstants.AppendSupervisorLog($\"Restart asked by the phone: {msg}\");\n                    }\n                    _mobileViewport.CancelDisconnectGrace();\n"),
        ("                    _notificationMonitor.Stop();\n                    _clipboardSync.Stop();\n                    StopAllStreams();\n",
         "                    _phoneConnected = false;\n                    _notificationMonitor.Stop();\n                    _clipboardSync.Stop();\n                    StopAllStreams();\n                    if (_resume?.Over(Environment.TickCount64, gone: true) is { } why) EndResume(why);\n"),
        ("        _hostBridge.StopHost();\n        _sleepPreventer", "        _hostBridge.StopHost();\n        _phoneConnected = false;\n        _sleepPreventer"),
        ("            ActiveStreamCount = _activeStreamCount,", "            ActiveStreamCount = Math.Max(_activeStreamCount, _phoneConnected ? 1 : 0),"),
        # 手机打的字不留：上游把它放进状态行（连着的人断线、拖到一半时按着的键在 InputInjector 里松开）
        ("            _dispatcher.BeginInvoke(() => _lastStatusLog = L10n.F(\"input.log_prefix\", msg));\n", "            _ = msg; // Pearnly: what the phone types is never kept\n"),
        ("    private void StopAllStreams()\n    {\n", "    private void StopAllStreams()\n    {\n        _inputInjector.ReleaseHeldButton();\n"),
        ("        if (!_isHostRunning) return;\n        _mobileViewport.RestoreAll();\n", "        if (!_isHostRunning) return;\n        _inputInjector.ReleaseHeldButton();\n        _mobileViewport.RestoreAll();\n"),
        ("                    : _dispatcher.Invoke(() => ProcessIpcRequestOnDispatcher(req));",
         "                    : !MaySend(pipe, req.Cmd)\n                        ? new ServiceIpcResponse { Ok = false, Error = \"Not allowed.\" }\n"
         "                        : _dispatcher.Invoke(() => ProcessIpcRequestOnDispatcher(req));"),
    ],
    # ── 拖到一半、按着组合键时断线：松开按着的鼠标键与键盘键，不然办公室的电脑会一直拖着、打字全成了快捷键 ──
    APP + "Host/InputInjector.cs": [
        ("    public void PasteDroppedFiles(",
         "    private uint _heldUpFlag;\n    private readonly List<ushort> _heldKeys = new(); // only touched on the input thread\n\n"
         "    /// <summary>Pearnly: the phone left with a button or a key down (its link dropped in the middle of a drag or a key press).</summary>\n"
         "    public void ReleaseHeldButton()\n    {\n        if (_disposed) return;\n        _queue.TryAdd(() =>\n        {\n"
         "            if (_heldUpFlag == 0 && _heldKeys.Count == 0) return;\n"
         "            EnsureInputThreadSyncedToDesktop(forceNow: true);\n"
         "            if (_heldKeys.Count > 0)\n            {\n"
         "                var up = Enumerable.Reverse(_heldKeys).Select(key => MakeVkInput(key, false)).ToArray();\n"
         "                Win32Interop.SendInput((uint)up.Length, up, Marshal.SizeOf<Win32Interop.INPUT>());\n"
         "                _heldKeys.Clear();\n            }\n"
         "            if (_heldUpFlag == 0 || !Win32Interop.GetCursorPos(out var at)) return;\n"
         "            SendMouseAbsolute(at.X, at.Y, _heldUpFlag, 0);\n            _heldUpFlag = 0;\n        });\n    }\n\n"
         "    public void PasteDroppedFiles("),
        ("                    if (SendMouseAbsolute(px, py, downFlag, 0) == 0 && !IsCurrentProcessAdmin && !IsRunningAsSystem)\n                    {\n                        WarnUipiBlocked(Win32Interop.GetForegroundWindow(), 0);",
         "                    _heldUpFlag = downFlag << 1; // LEFT 2/4, RIGHT 8/16, MIDDLE 32/64\n"
         "                    if (SendMouseAbsolute(px, py, downFlag, 0) == 0 && !IsCurrentProcessAdmin && !IsRunningAsSystem)\n                    {\n                        WarnUipiBlocked(Win32Interop.GetForegroundWindow(), 0);"),
        ("                    SendMouseAbsolute(px, py, upFlag, 0);\n                }\n                InspectAndEmitCursor();\n                break;\n            }\n            case \"scroll\":\n            {\n                var (wheelX, wheelY) = ComputeScrollWheelDeltas(\n                    MultiWindowCaptureManager.FullDesktopWindowId,",
         "                    SendMouseAbsolute(px, py, upFlag, 0);\n                    _heldUpFlag = 0;\n                }\n                InspectAndEmitCursor();\n                break;\n            }\n            case \"scroll\":\n            {\n                var (wheelX, wheelY) = ComputeScrollWheelDeltas(\n                    MultiWindowCaptureManager.FullDesktopWindowId,"),
        # 8 这一位是 Windows 键，不是苹果的 ⌘（D-229）：按哪几下由 key_chord.cs 定；关窗口那条只认上游自己的「关窗口」位
        ('if ((msg.IsDown ?? true) && kc == 13 /* W */ && ((mods & KeyCodeMapper.ModCmd) != 0 || (mods & 256u) != 0))',
         'if ((msg.IsDown ?? true) && kc == 13 /* W */ && (mods & 256u) != 0)'),
        ('if (hwnd != IntPtr.Zero && cgKeyCode == 13 /* W */ && ((modifiers & KeyCodeMapper.ModCmd) != 0 || (modifiers & 256u) != 0))',
         'if (hwnd != IntPtr.Zero && cgKeyCode == 13 /* W */ && (modifiers & 256u) != 0)'),
        ("        bool isModifierKey = vk is 0x10 or 0xA0 or 0xA1 or 0x11 or 0xA2 or 0xA3 or 0x12 or 0xA4 or 0xA5 or 0x5B or 0x5C;\n"
         "\n"
         "        // Translate Mac/iOS/Android Command+<Key> shortcuts (Copy/Paste/Undo/Zoom `⌘+`/`⌘-`, Send `⌘+Enter`,\n"
         "        // Comment `⌘+/`, Jump/Delete Word `⌘+←/→/⌫`, Switch Tab `⌘+Tab`, etc.) into Windows Ctrl+<Key>\n"
         "        bool cmdAsCtrl = (modifiers & KeyCodeMapper.ModCmd) != 0 && !isModifierKey && vk != 0x1B;\n"
         "        bool wantCtrl = ((modifiers & KeyCodeMapper.ModCtrl) != 0) || cmdAsCtrl;\n"
         "        bool wantShift = (modifiers & KeyCodeMapper.ModShift) != 0;\n"
         "        bool wantAlt = (modifiers & KeyCodeMapper.ModAlt) != 0;\n"
         "\n"
         "        if (isDown && vk == 0x56 /* V */ && wantCtrl)\n"
         "        {\n"
         "            AwaitPendingClipboardCommits();\n"
         "        }\n"
         "\n"
         "        var inputs = new List<Win32Interop.INPUT>(8);\n"
         "\n"
         "        if (isDown && !isModifierKey)\n"
         "        {\n"
         "            if (wantCtrl) inputs.Add(MakeVkInput(0x11, true));\n"
         "            if (wantShift) inputs.Add(MakeVkInput(0x10, true));\n"
         "            if (wantAlt) inputs.Add(MakeVkInput(0x12, true));\n"
         "        }\n"
         "\n"
         "        inputs.Add(MakeVkInput(vk, isDown));\n"
         "\n"
         "        if (!isDown && !isModifierKey)\n"
         "        {\n"
         "            if (wantAlt) inputs.Add(MakeVkInput(0x12, false));\n"
         "            if (wantShift) inputs.Add(MakeVkInput(0x10, false));\n"
         "            if (wantCtrl) inputs.Add(MakeVkInput(0x11, false));\n"
         "        }\n"
         "\n",
         "        var steps = Pearnly.KeyChord.Plan(vk, isDown, modifiers);\n"
         "        Pearnly.KeyChord.Track(_heldKeys, steps);\n"
         "\n"
         "        if (isDown && vk == 0x56 /* V */ && (modifiers & KeyCodeMapper.ModCtrl) != 0)\n"
         "        {\n"
         "            AwaitPendingClipboardCommits();\n"
         "        }\n"
         "\n"
         "        var inputs = steps.Select(one => MakeVkInput(one.Key, one.Down)).ToList();\n"
         "\n"),
    ],
    # ── 手机上久没人动时把帧率压到 1 帧（上游最低 15 帧）──
    # 剪贴板只互通文字。上游还会把电脑上复制的文件（最大 512 MB）、图片自动整个发出去：没人要它，白烧流量，去掉。
    # Excel 复制时文字、图片都有，上游先认图片，字就到不了：有字先认字。
    # 「最近见过的不再发、不再收」也去掉：同一段字隔了别的再复制一次，对面贴出来的会是旧内容。
    # 复制了不是文字的（文件、图片、密码、太长的）：发一个空的过去，让那头知道「电脑这边是新的」，按粘贴键时不拿它的旧文字来盖。
    # 不留进 Windows 剪贴板历史、不进云剪贴板的（浏览器、密码软件复制密码时这样标）也当密码，不外发。
    APP + "Shared/ClipboardSyncManager.cs": [
        # 读的时候出错的，下一轮重来（有的程序先放文字、关上剪贴板再补标记：问完要等下一轮才发，那时序号已经变了）
        ("            // Clipboard may be momentarily locked by another process; next tick or pre-paste will catch up\n",
         "            // Clipboard may be momentarily locked by another process; next tick or pre-paste will catch up\n            if (seqChanged) _lastSequenceNumber = unchecked(curSeq - 1);\n"),
        ("            // Respect Windows password manager concealed clipboard markers",
         "            bool? may = !System.Windows.Forms.Clipboard.ContainsText() || System.Windows.Forms.Clipboard.ContainsFileDropList() ? false : Pearnly.ClipboardMarks.MaySend(curSeq);\n"
         "            if (may == null) return false; // asked; the answer is there next time\n"
         "            if (may == false || !System.Windows.Forms.Clipboard.ContainsText() || System.Windows.Forms.Clipboard.ContainsFileDropList())\n            {\n"
         "                _lastSequenceNumber = curSeq;\n                if (seqChanged) OnSendText?.Invoke(\"other\", \"\");\n                return false;\n            }\n\n"
         "            // Respect Windows password manager concealed clipboard markers"),
        ("            var imgPayload = ExtractImageFromClipboard(dataObj);\n", "            var imgPayload = System.Windows.Forms.Clipboard.ContainsText() ? null : ExtractImageFromClipboard(dataObj);\n"),
        ("                    if (utf8.Length <= MaxTextBytes)\n", "                    if (utf8.Length > MaxTextBytes && seqChanged) OnSendText?.Invoke(\"other\", \"\");\n                    if (utf8.Length <= MaxTextBytes)\n"),
        # 读出来的就是问过的那一段：中间换了的不发，下一轮按新的重新问
        ("                string text = System.Windows.Forms.Clipboard.GetText();\n",
         "                string text = System.Windows.Forms.Clipboard.GetText();\n"
         "                if (curSeq != Win32Interop.GetClipboardSequenceNumber())\n                {\n"
         "                    _lastSequenceNumber = unchecked(curSeq - 1);\n                    return false;\n                }\n"),
        ("                        if (seqChanged && !HasSeenAny(new[] { hash }))\n", "                        if (seqChanged)\n"),
        ("                if (HasSeenAny(textHashes))\n                {\n                    if (sourceBridge != null)\n                        RecordPeerHolds(sourceBridge, localTextHash, null);\n                    return;\n                }\n", ""),
    ],
    APP + "Host/ScreenCaptureEngine.cs": [
        ("Math.Max(q.Mode == StreamQualityModes.Locked ? 1 : 15, q.MaxFps)", "Math.Max(1, q.MaxFps)"),
        # Windows 的编码器最低收 15 帧：编码器照 15 帧配，只把抓屏放慢
        ("int encoderFps = locked || originalRelay ? Math.Max(15, effFps) : effFps;", "int encoderFps = Math.Max(15, effFps);"),
        # 连着时换了分辨率、缩放（D-255）：尺寸跟着换，下面按新尺寸重开编码器；马上送一张整帧，对面收到新尺寸，点的位置才对得上
        ("            while (!ct.IsCancellationRequested)\n            {\n                if (_streamPaused)\n",
         "            var screen = new Pearnly.ScreenSize(Win32Interop.GetSystemMetrics(Win32Interop.SM_CXSCREEN),\n"
         "                Win32Interop.GetSystemMetrics(Win32Interop.SM_CYSCREEN), Win32Interop.GetDpiScale(IntPtr.Zero));\n"
         "            while (!ct.IsCancellationRequested)\n            {\n                if (_streamPaused)\n"),
        ("                long frameStartMs = sw.ElapsedMilliseconds;\n",
         "                long frameStartMs = sw.ElapsedMilliseconds;\n\n"
         "                if (_isFullDesktop)\n                {\n"
         "                    int nowW = Win32Interop.GetSystemMetrics(Win32Interop.SM_CXSCREEN), nowH = Win32Interop.GetSystemMetrics(Win32Interop.SM_CYSCREEN);\n"
         "                    double nowScale = Win32Interop.GetDpiScale(IntPtr.Zero);\n"
         "                    if (screen.Changed(nowW, nowH, nowScale))\n                    {\n"
         "                        lock (_sync)\n                        {\n"
         "                            _physicalWidth = nowW;\n                            _physicalHeight = nowH;\n"
         "                            _logicalWidth = (float)(nowW / nowScale);\n                            _logicalHeight = (float)(nowH / nowScale);\n"
         "                        }\n                        _forceKeyframe = true;\n"
         "                        OpenUULogger.Shared.Info(\"CAPTURE\", $\"screen is now {nowW}x{nowH} scale={nowScale}\");\n"
         "                    }\n                }\n"),
    ],
    # ── 用户看得到的名字（D-202）：文件、日志、数据文件夹、局域网里的名字 ──
    APP + "app.manifest": [('name="ren.onekb.openuu.windows"', 'name="Pearnly.CC.RemoteControl"')],
    APP + "Shared/OpenUUNativeMethods.cs": [
        ('CoreDll = "openuu_core"', 'CoreDll = "cc_remote_core"'),
        ('MediaDll = "openuu_win_media"', 'MediaDll = "cc_remote_media"'),
    ],
    APP + "Shared/OpenUUBridge.cs": [
        ('            name = "OpenUU-PC";', '            name = "CC-PC";'),
        ('"Failed to create OpenUURuntime (openuu_core.dll)."', '"Failed to start the remote control core (cc_remote_core.dll)."'),
    ],
    APP + "Shared/OpenUULogger.cs": [
        ('"OpenUU", "Logs")', '"CC Remote Control", "Logs")'),
        ('Path.Combine(baseDir, "openuu.log")', 'Path.Combine(baseDir, "remote-control.log")'),
        ('Path.Combine(LogDirectoryPath, "openuu.prev.log")', 'Path.Combine(LogDirectoryPath, "remote-control.prev.log")'),
    ],
    APP + "Host/MobileViewportCoordinator.cs": [
        ('dir = Path.Combine(localAppData, "OpenUU");', 'dir = Path.Combine(localAppData, "CC Remote Control");'),
        ('? Path.Combine(envLocal, "OpenUU")', '? Path.Combine(envLocal, "CC Remote Control")'),
    ],
    APP + "Service/OpenUUWindowsService.cs": [
        ('"Starting OpenUUService SCM dispatcher (Session 0)..."', '"Starting the CC Remote Control service..."'),
        ('"OpenUUService entered RUNNING state."', '"CC Remote Control service is running."'),
        ('"OpenUUService stopped cleanly."', '"CC Remote Control service stopped cleanly."'),
        ('Path.Combine(AppContext.BaseDirectory, "OpenUU.exe")', 'Path.Combine(AppContext.BaseDirectory, "CC-Remote-Control.exe")'),
    ],
    # 编译时的版本信息（文件属性）
    "crates/openuu-core/build.rs": [
        (r'VALUE "CompanyName", "OpenUU\0"', r'VALUE "CompanyName", "Pearnly\0"'),
        (r'VALUE "FileDescription", "OpenUU Core Transport Library\0"', r'VALUE "FileDescription", "CC Remote Control\0"'),
        (r'VALUE "InternalName", "openuu_core.dll\0"', r'VALUE "InternalName", "cc_remote_core.dll\0"'),
        (r'VALUE "OriginalFilename", "openuu_core.dll\0"', r'VALUE "OriginalFilename", "cc_remote_core.dll\0"'),
        (r'VALUE "ProductName", "OpenUU\0"', r'VALUE "ProductName", "CC Remote Control\0"'),
    ],
    # 开着的时候在局域网里报的名字：网络工具里看得到。只有上游自己的客户端按它找电脑，CC 的网页不用
    "crates/openuu-core/src/discovery.rs": [
        ('SERVICE_TYPE: &str = "_openuu._udp.local."', 'SERVICE_TYPE: &str = "_cc-remote._udp.local."'),
        ('format!("openuu-{}", &device_id', 'format!("cc-remote-{}", &device_id'),
    ],
    # ── 只当系统服务用：没有自己的窗口、托盘、更新、社区 ──
    APP + "App/Program.cs": [
        ("        var app = new OpenUUApplication();\n        app.InitializeComponent();\n        return app.Run();",
         "        if (HasFlag(args, \"--power\"))\n            return Pearnly.Power.Run(args);\n\n        return 0; // Pearnly: no window of its own; CC is the only entry."),
    ],
    # ── 装的时候记下原来的 Ctrl+Alt+Del 策略，卸载时还原 ──
    APP + "Service/WindowsServiceManager.cs": [
        # 这两样和上游同名时，装我们的会叫用户自己装的 OpenUU 退出、删掉它的开机启动
        ('StandaloneStartupTaskName = "OpenUUAutoStart"', 'StandaloneStartupTaskName = "CCRemoteControlAutoStart"'),
        ('UserRunValueName = "OpenUU"', 'UserRunValueName = "CC Remote Control"'),
        (r'@"Local\OpenUU.TakeoverExit.v1"', r'@"Local\Pearnly.RemoteHost.TakeoverExit.v1"'),
        ('"Timed out waiting for OpenUUService to enter RUNNING state."', '"Timed out waiting for the CC Remote Control service to run."'),
        ("            int desired = current | 1;\n",
         "            int desired = current | 1;\n"
         "            if (!File.Exists(OpenUUServiceConstants.PreviousSasPolicyPath))\n"
         "                File.WriteAllText(OpenUUServiceConstants.PreviousSasPolicyPath, key.GetValue(\"SoftwareSASGeneration\") is int before ? before.ToString() : \"none\");\n"),
        ("    public static int RunCliUninstall()\n    {\n        bool ok = UninstallService(out string? err);\n",
         "    private static void RestoreSoftwareSasPolicy()\n    {\n        try\n        {\n"
         "            string before = File.ReadAllText(OpenUUServiceConstants.PreviousSasPolicyPath).Trim();\n"
         "            using var key = Registry.LocalMachine.OpenSubKey(@\"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System\", writable: true);\n"
         "            if (int.TryParse(before, out int value)) key?.SetValue(\"SoftwareSASGeneration\", value, RegistryValueKind.DWord);\n"
         "            else if (before == \"none\") key?.DeleteValue(\"SoftwareSASGeneration\", throwOnMissingValue: false);\n"
         "            File.Delete(OpenUUServiceConstants.PreviousSasPolicyPath);\n        }\n        catch\n        {\n        }\n    }\n\n"
         "    public static int RunCliUninstall()\n    {\n        bool ok = UninstallService(out string? err);\n        if (ok) RestoreSoftwareSasPolicy();\n"),
        ("            if (string.Equals(args[i], \"--migrate-from\", StringComparison.OrdinalIgnoreCase))\n                migrateFrom = args[i + 1];\n",
         "            if (string.Equals(args[i], \"--migrate-from\", StringComparison.OrdinalIgnoreCase))\n                migrateFrom = args[i + 1];\n"
         "            if (string.Equals(args[i], \"--allow-user\", StringComparison.OrdinalIgnoreCase))\n            {\n"
         "                var sid = new SecurityIdentifier(args[i + 1]); // throws on anything that is not a SID: nothing gets installed\n"
         "                OpenUUServiceConstants.EnsureProgramDataDirectories();\n"
         "                if (!OpenUUServiceConstants.AllowedUsers().Contains(sid))\n                    File.AppendAllLines(OpenUUServiceConstants.AllowedUserPath, new[] { sid.Value });\n            }\n"),
    ],
    APP + "OpenUUApp.csproj": [
        ("<AssemblyName>OpenUU</AssemblyName>", "<AssemblyName>CC-Remote-Control</AssemblyName>\n    <AssemblyTitle>CC Remote Control</AssemblyTitle>"),   # 文件说明：任务管理器、系统弹框显示的是它
        ("<Company>OpenUU</Company>", "<Company>Pearnly</Company>"),
        ("<Product>OpenUU</Product>", "<Product>CC Remote Control</Product>"),
        ("<Description>OpenUU - 免费开源远程控制与独家单应用无缝窗口工具 (Windows 控制端 &amp; 被控端)</Description>",
         "<Description>CC Remote Control</Description>\n    <SatelliteResourceLanguages>en</SatelliteResourceLanguages>"),
    ],
    # ── 不连上游作者的任何服务器 ──
    # 地址空着时上游会改回作者的，所以默认值本身要空
    "crates/openuu-core/src/identity.rs": [
        ('DEFAULT_COORD_URL: &str = "https://openuu.1kb.ren"', 'DEFAULT_COORD_URL: &str = ""'),
        ('DEFAULT_RELAY_URL: &str = "https://openuu-relay.1kb.ren"', 'DEFAULT_RELAY_URL: &str = ""'),
        ('DEFAULT_RELAY_AUTH_TOKEN: &str = "openuu-public-relay-fair-use"', 'DEFAULT_RELAY_AUTH_TOKEN: &str = ""'),
        ("            relay_auth_token: default_relay_auth_token(),\n            enable_public_fallback: true,",
         "            relay_auth_token: default_relay_auth_token(),\n            enable_public_fallback: false,"),
    ],
    # 没传完的半截文件的名字（页面 lib/remote-link.ts 的 PART 同一个）
    "crates/openuu-core/src/transport.rs": [
        ('os.push(".openuu.part");', 'os.push(".cc-part");'),
        # 直连着的时候文件也走直连（上游一律走中转）：见 direct_files.rs
        ("                    Some(pb::control_envelope::Payload::TermData(td)) => {\n                        if let Some(m) = pty_enabled_mgr.as_ref() {",
         "                    Some(pb::control_envelope::Payload::TermData(td)) if td.term_id == crate::direct_files::TERM => {\n"
         "                        let policy = policy_ref.read().map(|p| p.to_fs_policy()).unwrap_or_default();\n"
         "                        let reply = reply_tx.clone();\n"
         "                        tokio::spawn(async move {\n"
         "                            let done = tokio::task::spawn_blocking(move || crate::direct_files::take(&policy, &td.data)).await;\n"
         "                            if let Ok(Some(progress)) = done {\n"
         "                                let env = pb::ControlEnvelope { seq: 0, payload: Some(pb::control_envelope::Payload::FileTransferProgress(progress)) };\n"
         "                                if let Ok(framed) = encode_control(&env) {\n"
         "                                    let _ = reply.send((framed, false)).await;\n"
         "                                }\n                            }\n                        });\n                    }\n"
         "                    Some(pb::control_envelope::Payload::TermData(td)) => {\n                        if let Some(m) = pty_enabled_mgr.as_ref() {"),
        ("                                    let remote_path_str = path.to_string_lossy().to_string();\n",
         "                                    if is_webrtc && dl.max_bytes > 0 && dl.max_bytes <= crate::direct_files::MAX_PIECE {\n"
         "                                        let made = tokio::task::spawn_blocking(move || {\n                                            crate::direct_files::give(&path, &dl.transfer_id, accepted_offset, total_size, dl.max_bytes)\n                                                .map_err(|e| crate::direct_files::failed(&dl.transfer_id, &e.to_string()))\n                                        }).await;\n"
         "                                        let payload = match made {\n"
         "                                            Ok(Ok(data)) => pb::control_envelope::Payload::TermData(pb::TermData { term_id: crate::direct_files::TERM, data, seq: 0 }),\n"
         "                                            Ok(Err(why)) => pb::control_envelope::Payload::FileTransferProgress(why),\n"
         "                                            Err(_) => return,\n                                        };\n"
         "                                        if let Ok(framed) = encode_control(&pb::ControlEnvelope { seq: 0, payload: Some(payload) }) {\n"
         "                                            let _ = reply_dl.send((framed, false)).await;\n                                        }\n                                        return;\n                                    }\n"
         "                                    let remote_path_str = path.to_string_lossy().to_string();\n"),
        # 走中转的文件流：网络盘上的也按登录的那个人开；打不开就把原因告诉手机（上游丢掉不说）
        ("                                    let _ = send_file_transfer_stream(\n", "                                    let asked = dl.transfer_id.clone();\n                                    let sent = send_file_transfer_stream(\n"),
        ("                                        dl.max_bytes,\n                                        link_mode.to_string(),\n                                    )\n                                    .await;\n",
         "                                        dl.max_bytes,\n                                        link_mode.to_string(),\n                                    )\n                                    .await;\n"
         "                                    if let Err(why) = sent {\n"
         "                                        let env = pb::ControlEnvelope { seq: 0, payload: Some(pb::control_envelope::Payload::FileTransferProgress(crate::direct_files::failed(&asked, &why.to_string()))) };\n"
         "                                        if let Ok(framed) = encode_control(&env) {\n                                            let _ = reply_dl.send((framed, false)).await;\n                                        }\n                                    }\n"),
        ("                                        Ok(p) if p.is_file() => match std::fs::metadata(&p) {",
         "                                        Ok(p) if crate::signed_in_user::for_path(&p, || p.is_file()) => match crate::signed_in_user::for_path(&p, || std::fs::metadata(&p)) {"),
        ("\n\n    let meta = std::fs::metadata(&local_path)\n", "\n\n    let meta = crate::signed_in_user::for_path(&local_path, || std::fs::metadata(&local_path))\n"),
        ("\n\n    let mut file = std::fs::File::open(&local_path)\n", "\n\n    let mut file = crate::signed_in_user::for_path(&local_path, || std::fs::File::open(&local_path))\n"),
        ("    let file_res = if offset > 0 && part_path.exists() {", "    let file_res = crate::signed_in_user::for_path(&part_path, || if offset > 0 && part_path.exists() {"),
        ("    };\n\n    let mut out_file = match file_res {", "    });\n\n    let mut out_file = match file_res {"),
        ("        let _ = std::fs::remove_file(&part_path);\n", "        let _ = crate::signed_in_user::for_path(&part_path, || std::fs::remove_file(&part_path));\n"),
        ("        if let Err(e) = std::fs::rename(&part_path, &dest_path) {", "        if let Err(e) = crate::signed_in_user::for_path(&dest_path, || std::fs::rename(&part_path, &dest_path)) {"),
    ],
    "crates/openuu-core/src/lib.rs": [
        ("pub mod fs_service;\n", "mod direct_files;\nmod signed_in_user;\npub mod fs_service;\n"),
    ],
    # ── 文件：从登录的那个人的桌面、文档、网络盘看起（组件是系统账号，自己没有这些）：见 signed_in_user.rs ──
    "crates/openuu-core/src/fs_service.rs": [
        ("pub fn resolve_safe_path(\n    policy: &FsPolicy,\n    raw_path: &str,\n    must_exist: bool,\n) -> std::result::Result<PathBuf, String> {\n",
         "pub fn resolve_safe_path(policy: &FsPolicy, raw_path: &str, must_exist: bool) -> std::result::Result<PathBuf, String> {\n"
         "    crate::signed_in_user::for_path(raw_path.trim(), || resolve_as_is(policy, raw_path, must_exist))\n}\n\n"
         "fn resolve_as_is(\n    policy: &FsPolicy,\n    raw_path: &str,\n    must_exist: bool,\n) -> std::result::Result<PathBuf, String> {\n"),
        ("        fs::canonicalize(&candidate).map_err(", "        crate::signed_in_user::canonical(&candidate).map_err("),
        ("        return fs::canonicalize(path).map_err(", "        return crate::signed_in_user::canonical(path).map_err("),
        ("    let mut base = fs::canonicalize(&existing).map_err(", "    let mut base = crate::signed_in_user::canonical(&existing).map_err("),
        ("            return root.clone();\n        }\n        dirs::home_dir()\n", "            return root.clone();\n        }\n        crate::signed_in_user::home()\n"),
        ("    if let Some(h) = dirs::home_dir() {", "    if let Some(h) = crate::signed_in_user::home() {"),
        ("    if let Some(d) = dirs::desktop_dir() {", "    if let Some(d) = crate::signed_in_user::desktop() {"),
        ("    if let Some(d) = dirs::download_dir() {", "    if let Some(d) = crate::signed_in_user::downloads() {"),
        ("    if let Some(d) = dirs::document_dir() {", "    if let Some(d) = crate::signed_in_user::documents() {"),
        ("        for letter in b'A'..=b'Z' {\n", "        let users = crate::signed_in_user::drives();\n        for letter in b'A'..=b'Z' {\n"),
        ("            if Path::new(&drive).exists() {", "            if users & (1 << (letter - b'A')) != 0 {"),
        ("pub fn handle_fs_request(policy: &FsPolicy, req: &pb::FsRequest) -> pb::FsResponse {\n",
         "pub fn handle_fs_request(policy: &FsPolicy, req: &pb::FsRequest) -> pb::FsResponse {\n"
         "    let path = match &req.op {\n"
         "        Some(pb::fs_request::Op::ListDir(op)) => op.path.as_str(),\n"
         "        Some(pb::fs_request::Op::Stat(op)) => op.path.as_str(),\n"
         "        Some(pb::fs_request::Op::Mkdir(op)) => op.path.as_str(),\n"
         "        Some(pb::fs_request::Op::Rename(op)) => op.from_path.as_str(),\n"
         "        Some(pb::fs_request::Op::Delete(op)) => op.path.as_str(),\n"
         "        Some(pb::fs_request::Op::Preview(op)) => op.path.as_str(),\n"
         "        _ => \"\",\n    };\n"
         "    crate::signed_in_user::for_path(path.trim(), || answer_fs_request(policy, req))\n}\n\n"
         "fn answer_fs_request(policy: &FsPolicy, req: &pb::FsRequest) -> pb::FsResponse {\n"),
    ],
    # 终端从登录的那个人的目录开始
    "crates/openuu-core/src/pty_service.rs": [
        ("            return p;\n        }\n    }\n    dirs::home_dir()\n", "            return p;\n        }\n    }\n    crate::signed_in_user::home()\n"),
    ],
    # 一次性密码不进状态行与日志
    "crates/openuu-core/src/ffi.rs": [
        ('"host listening on port {local_port} | 设备码: {} (PIN: {pin})"', '"host listening on port {local_port} | 设备码: {}"'),
    ],
    # ── 更容易直连：给网页这条路也向路由器申请端口映射（UPnP / NAT-PMP / PCP），断开时撤掉 ──
    "crates/openuu-core/Cargo.toml": [
        ('mdns-sd = "0.11"\n', 'mdns-sd = "0.11"\nportmapper = "0.20"\n'),
        ('"Win32_NetworkManagement_Ndis"]', '"Win32_NetworkManagement_Ndis", "Win32_Foundation", "Win32_Security", "Win32_Storage_FileSystem", "Win32_System_Com", "Win32_System_RemoteDesktop", "Win32_UI_Shell"]'),
    ],
    "Cargo.lock": [
        (' "libadb",\n "mdns-sd",\n "prost",\n', ' "libadb",\n "mdns-sd",\n "portmapper",\n "prost",\n'),
    ],
    "crates/openuu-core/src/webrtc_p2p.rs": [
        # 直连先用固定端口：路由器不支持自动映射时，管路由器的人可以手工放行 UDP 39482；被占着就随便用一个
        ("        if let Ok(sock) = UdpSocket::bind(SocketAddr::new(IpAddr::V4(ip), 0)).await {",
         "        let fixed = UdpSocket::bind(SocketAddr::new(IpAddr::V4(ip), 39482)).await;\n"
         "        let bound_now = match fixed {\n            Ok(sock) => Ok(sock),\n            Err(_) => UdpSocket::bind(SocketAddr::new(IpAddr::V4(ip), 0)).await,\n        };\n"
         "        if let Ok(sock) = bound_now {"),
        ("    let (stun_tx, stun_rx) = mpsc::channel(8);\n    let mut gathering = trickle.is_some();\n",
         "    let mapping = trickle.as_ref().and_then(|(socket, mid, index)| {\n"
         "        let base = socket.local_addr().ok()?;\n"
         "        let client = portmapper::Client::default();\n"
         "        client.update_local_port(std::num::NonZeroU16::new(base.port())?);\n"
         "        client.procure_mapping();\n"
         "        Some((client.watch_external_address(), client, base, mid.clone(), *index))\n"
         "    });\n"
         "    let (mut mapped, mapper) = match mapping {\n"
         "        Some((seen, client, base, mid, index)) => (Some(seen), Some((client, base, mid, index))),\n"
         "        None => (None, None),\n"
         "    };\n"
         "    let (stun_tx, stun_rx) = mpsc::channel(8);\n    let mut gathering = trickle.is_some();\n"),
        ("            pkt = udp_rx.recv() => {\n",
         "            found = async { match mapped.as_mut() { Some(seen) => seen.changed().await.is_ok(), None => std::future::pending().await } } => {\n"
         "                let external = mapped.as_mut().and_then(|seen| *seen.borrow_and_update());\n"
         "                if !found {\n                    mapped = None;\n                }\n"
         "                if let (Some(external), Some((_, base, mid, index))) = (external, mapper.as_ref()) {\n"
         "                    let external = SocketAddr::V4(external);\n"
         "                    if !is_lan_or_private_ip(external.ip()) && !is_unusable_direct_ip(external.ip()) {\n"
         "                        if let Some(added) = Candidate::server_reflexive(external, *base, Protocol::Udp).ok().and_then(|c| rtc.add_local_candidate(c)) {\n"
         "                            info!(\"router port mapping ready\");\n"
         "                            let env = pb::ControlEnvelope { seq: 0, payload: Some(pb::control_envelope::Payload::WebrtcSignal(pb::WebRtcSignal {\n"
         "                                kind: pb::web_rtc_signal::Kind::IceCandidate as i32, sdp_or_candidate: added.to_sdp_string(), mid: mid.clone(), mline_index: *index })) };\n"
         "                            if let Ok(framed) = encode_control(&env) {\n"
         "                                let _ = iroh_ctrl_in_tx.try_send(framed);\n"
         "                            }\n                        }\n                    }\n                }\n            }\n"
         "            pkt = udp_rx.recv() => {\n"),
        ("    if announced_ready {\n        // A frame queued on a failed SCTP association may never arrive.",
         "    if let Some((client, ..)) = mapper {\n        client.deactivate();\n        tokio::spawn(async move {\n            tokio::time::sleep(Duration::from_secs(2)).await;\n            drop(client);\n        });\n    }\n"
         "    if announced_ready {\n        // A frame queued on a failed SCTP association may never arrive."),
    ],
    "crates/openuu-core/src/wan.rs": [
        ('const OPENUU_STUN: &str = "openuu-relay.1kb.ren:3478";', 'const OPENUU_STUN: &str = "stun.l.google.com:19302";'),
        ('        "stun.chat.bilibili.com:3478",\n        "stun.cloudflare.com:3478",\n        "stun.relay.metered.ca:80",\n        "stun.douyucdn.cn:18000",\n        "stun.sipgate.net:10000",\n        OPENUU_STUN,',
         '        "stun.cloudflare.com:3478",\n        OPENUU_STUN,'),
    ],
}


def main(root: pathlib.Path) -> int:
    if (root / "VERSION").read_text(encoding="utf-8").strip().lstrip("v") != TAG:
        print(f"需要 OpenUU v{TAG} 的源码")
        return 2
    problems, ready = [], {}
    for name, pairs in CHANGES.items():
        raw = (root / name).read_bytes().decode("utf-8-sig")
        text = raw.replace("\r\n", "\n")
        for before, after in pairs:
            if text.count(before) != 1:
                problems.append(f"{name}: 对上 {text.count(before)} 次：{before[:80]!r}")
                continue
            text = text.replace(before, after)
        ready[root / name] = text
    if problems:
        print("\n".join(problems))
        return 1
    for path, text in ready.items():
        path.write_text(text, encoding="utf-8")
    for name in ("direct_files.rs", "signed_in_user.rs"):
        shutil.copyfile(pathlib.Path(__file__).with_name(name), root / "crates/openuu-core/src" / name)
    for name, target in (("power.cs", "PearnlyPower.cs"), ("restart_pass.cs", "PearnlyRestartPass.cs"), ("clipboard_marks.cs", "PearnlyClipboardMarks.cs"),
                         ("key_chord.cs", "PearnlyKeyChord.cs"), ("screen_size.cs", "PearnlyScreenSize.cs")):
        shutil.copyfile(pathlib.Path(__file__).with_name(name), root / APP / "Service" / target)
    shutil.copyfile(pathlib.Path(__file__).resolve().parents[1] / "assets/cc.ico", root / APP / "Resources/AppIcon.ico")
    print(f"改好 {len(ready)} 个文件、{sum(map(len, CHANGES.values()))} 处")
    return 0


if __name__ == "__main__":
    sys.exit(main(pathlib.Path(sys.argv[1])))
