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
        ('return Path.Combine(baseDir, "OpenUU");', 'return Path.Combine(baseDir, "Pearnly", "RemoteControl");'),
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
         "    /// <summary>The one Windows user (besides SYSTEM and administrators) who may use the pipe; written by the installer.</summary>\n"
         "    public static string AllowedUserPath => Path.Combine(ProgramDataConfigDir, \"allowed_user.txt\");\n"
         "    public static string PreviousSasPolicyPath => Path.Combine(ProgramDataConfigDir, \"previous_sas_policy.txt\");\n\n"
         "    public static SecurityIdentifier? AllowedUser()\n    {\n        try { return new SecurityIdentifier(File.ReadAllText(AllowedUserPath).Trim()); }\n        catch { return null; }\n    }\n\n"
         "    public static string ServiceSupervisorLogPath =>"),
    ],
    # ── 管道：另放开给安装它的那个 Windows 用户，只许几条命令 ──
    APP + "Service/ServiceHostWorker.cs": [
        ("            PipeAccessRights.ReadWrite,\n            AccessControlType.Allow\n        ));\n        return sec;",
         "            PipeAccessRights.ReadWrite,\n            AccessControlType.Allow\n        ));\n"
         "        if (OpenUUServiceConstants.AllowedUser() is { } user)\n"
         "            sec.AddAccessRule(new PipeAccessRule(user, PipeAccessRights.ReadWrite, AccessControlType.Allow));\n"
         "        // Never over the network, whoever asks.\n"
         "        sec.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null), PipeAccessRights.FullControl, AccessControlType.Deny));\n"
         "        return sec;"),
        ("    private void HandlePipeClient(NamedPipeServerStream pipe, CancellationToken ct)\n    {",
         "    private static readonly HashSet<string> LimitedCommands = new(StringComparer.Ordinal)\n"
         "        { \"get_status\", \"start_host\", \"stop_host\", \"regenerate_pin\", \"update_config\" };\n\n"
         "    /// <summary>Administrators and SYSTEM may send anything; the allowed user only what CC needs.</summary>\n"
         "    private static bool MaySend(NamedPipeServerStream pipe, string? cmd)\n    {\n"
         "        if (LimitedCommands.Contains((cmd ?? \"\").Trim().ToLowerInvariant())) return true;\n"
         "        bool full = false;\n"
         "        try\n        {\n            pipe.RunAsClient(() =>\n            {\n                using var id = WindowsIdentity.GetCurrent();\n"
         "                full = id.IsSystem || new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator);\n            });\n        }\n"
         "        catch\n        {\n        }\n        return full;\n    }\n\n"
         "    private void HandlePipeClient(NamedPipeServerStream pipe, CancellationToken ct)\n    {"),
        ("                    : _dispatcher.Invoke(() => ProcessIpcRequestOnDispatcher(req));",
         "                    : !MaySend(pipe, req.Cmd)\n                        ? new ServiceIpcResponse { Ok = false, Error = \"Not allowed.\" }\n"
         "                        : _dispatcher.Invoke(() => ProcessIpcRequestOnDispatcher(req));"),
    ],
    # ── 只当系统服务用：没有自己的窗口、托盘、更新、社区 ──
    APP + "App/Program.cs": [
        ("        var app = new OpenUUApplication();\n        app.InitializeComponent();\n        return app.Run();",
         "        return 0; // Pearnly: no window of its own; CC is the only entry."),
    ],
    # ── 装的时候记下原来的 Ctrl+Alt+Del 策略，卸载时还原 ──
    APP + "Service/WindowsServiceManager.cs": [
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
         "                File.WriteAllText(OpenUUServiceConstants.AllowedUserPath, sid.Value);\n            }\n"),
    ],
    APP + "OpenUUApp.csproj": [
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
    shutil.copyfile(pathlib.Path(__file__).resolve().parents[1] / "assets/cc.ico", root / APP / "Resources/AppIcon.ico")
    print(f"改好 {len(ready)} 个文件、{sum(map(len, CHANGES.values()))} 处")
    return 0


if __name__ == "__main__":
    sys.exit(main(pathlib.Path(sys.argv[1])))
