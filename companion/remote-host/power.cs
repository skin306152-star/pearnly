using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.Json;
using OpenUU.Service;

namespace Pearnly;

/// <summary>
/// Pearnly: lock, sleep, restart and shut down, asked for by the linked phone through its SYSTEM terminal
/// (<c>OpenUU.exe --power lock|sleep|restart|shutdown</c>). Nothing is forced: Windows asks about unsaved work as usual.
///
/// A restart leaves a note so the host opens once before anyone signs in: CC only starts after sign-in, and without it the
/// phone could never type the Windows password. The note carries the password this phone already holds, is read once, and is
/// worthless after <see cref="ResumeMinutes"/>. The folder is writable by SYSTEM and administrators only.
/// </summary>
internal static class Power
{
    internal const int ResumeMinutes = 15;

    private static string NotePath => Path.Combine(OpenUUServiceConstants.ProgramDataConfigDir, "resume_after_restart.json");

    private sealed record Note(string Pin, DateTime UntilUtc);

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
            "restart" => LeaveNote() && Shutdown("/r"),
            "shutdown" => Shutdown("/s"),
            _ => false,
        };
        OpenUUServiceConstants.AppendSupervisorLog($"Power '{what}' asked by the phone: {(ok ? "ok" : $"failed (Win32={Marshal.GetLastWin32Error()})")}.");
        return ok ? 0 : 1;
    }

    /// <summary>A timeout of 0 on purpose: any other value makes shutdown.exe close programs by force.</summary>
    private static bool Shutdown(string how)
    {
        using var process = Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "shutdown.exe"), how + " /t 0")
            { UseShellExecute = false, CreateNoWindow = true });
        return process != null && process.WaitForExit(10_000) && process.ExitCode == 0;
    }

    private static bool LeaveNote()
    {
        string pin = ServiceHostConfigStore.Load(OpenUUServiceConstants.ServiceHostConfigPath).HostPin;
        if (pin.Length < 8) return false; // only the strong one-time password CC sets
        File.WriteAllText(NotePath, JsonSerializer.Serialize(new Note(pin, DateTime.UtcNow.AddMinutes(ResumeMinutes))));
        return true;
    }

    /// <summary>The password to open with after a restart the phone asked for; null otherwise. Reading removes the note.</summary>
    internal static string? TakeResumePin()
    {
        try
        {
            if (!File.Exists(NotePath)) return null;
            string text = File.ReadAllText(NotePath);
            File.Delete(NotePath);
            var note = JsonSerializer.Deserialize<Note>(text);
            // Uptime tells a restart from the service merely starting again (an update, a crash).
            return note is { Pin.Length: >= 8 } && note.UntilUtc > DateTime.UtcNow && Environment.TickCount64 < ResumeMinutes * 60_000L ? note.Pin : null;
        }
        catch
        {
            return null;
        }
    }
}
