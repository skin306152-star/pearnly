using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using OpenUU.Service;

namespace Pearnly;

/// <summary>
/// Pearnly: lock, sleep, restart and shut down, asked for by the linked phone through its SYSTEM terminal
/// (<c>CC-Remote-Control.exe --power lock|sleep|restart|shutdown</c>). Nothing is forced: Windows asks about unsaved work as usual.
///
/// A restart leaves a <see cref="RestartPass"/>: CC only starts after sign-in, and without it the phone could never type the
/// Windows password. The folder is writable by SYSTEM and administrators only, so nobody else can leave one.
/// </summary>
internal static class Power
{
    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool LockWorkStation();

    [DllImport("powrprof.dll", SetLastError = true)]
    private static extern bool SetSuspendState(bool hibernate, bool force, bool wakeupEventsDisabled);

    internal static int Run(string[] args)
    {
        string what = args.SkipWhile(a => !string.Equals(a, "--power", StringComparison.OrdinalIgnoreCase)).Skip(1).FirstOrDefault() ?? "";
        bool ok = what switch
        {
            "lock" => LockWorkStation(),
            "sleep" => SetSuspendState(false, false, false),
            "restart" => Restart(),
            "shutdown" => Shutdown("/s"),
            _ => false,
        };
        OpenUUServiceConstants.AppendSupervisorLog($"Power '{what}' asked by the phone: {(ok ? "ok" : $"failed (Win32={Marshal.GetLastWin32Error()})")}.");
        return ok ? 0 : 1;
    }

    private static bool Restart()
    {
        string folder = OpenUUServiceConstants.ProgramDataConfigDir;
        if (!RestartPass.Leave(folder, ServiceHostConfigStore.Load(OpenUUServiceConstants.ServiceHostConfigPath).HostPin, DateTime.UtcNow)) return false;
        if (Shutdown("/r")) return true;
        RestartPass.Drop(folder);
        return false;
    }

    /// <summary>A timeout of 0 on purpose: any other value makes shutdown.exe close programs by force.</summary>
    private static bool Shutdown(string how)
    {
        using var process = Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "shutdown.exe"), how + " /t 0")
            { UseShellExecute = false, CreateNoWindow = true });
        return process != null && process.WaitForExit(10_000) && process.ExitCode == 0;
    }

}
