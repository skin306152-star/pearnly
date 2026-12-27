using System.IO;
using System.Text.Json;

namespace Pearnly;

/// <summary>
/// Pearnly: the one way in before anyone signs in, after a restart the linked phone asked for. As narrow as it can be:
/// left only by that restart, holds only the one-time password that phone already has, read once, good for one connection,
/// worthless after <see cref="Minutes"/>. No Windows calls here, so the rules are tested without Windows (tests/restart_pass_test.cs).
/// </summary>
internal sealed class RestartPass
{
    internal const int Minutes = 15;
    internal const int StaleSeconds = 120; // a shutdown that has not happened by then was called off by someone at the computer
    internal const int MinPinLength = 8; // the strong password CC sets, never the six digits upstream falls back to

    private sealed record Note(string Pin, DateTime UntilUtc);

    internal static string PathIn(string folder) => Path.Combine(folder, "resume_after_restart.json");

    internal static bool Leave(string folder, string pin, DateTime nowUtc)
    {
        if (pin.Length < MinPinLength) return false;
        File.WriteAllText(PathIn(folder), JsonSerializer.Serialize(new Note(pin, nowUtc.AddMinutes(Minutes))));
        return true;
    }

    internal static void Drop(string folder)
    {
        try { File.Delete(PathIn(folder)); } catch (IOException) { }
    }

    /// <summary>
    /// True when a note was left but Windows is still up: the restart was called off (an unsaved document, someone chose Cancel).
    /// Without this, the next restart within the quarter of an hour, by whoever, would open the computer for that phone.
    /// </summary>
    internal static bool DropStale(string folder, DateTime nowUtc)
    {
        string path = PathIn(folder);
        if (!File.Exists(path)) return false;
        var age = nowUtc - File.GetLastWriteTimeUtc(path);
        if (age >= TimeSpan.Zero && age <= TimeSpan.FromSeconds(StaleSeconds)) return false;
        Drop(folder);
        return true;
    }

    /// <summary>Null unless this is the first look after a real restart, in time. The note is gone either way.</summary>
    internal static RestartPass? Take(string folder, DateTime nowUtc, long uptimeMs)
    {
        string path = PathIn(folder);
        try
        {
            if (!File.Exists(path)) return null;
            string text = File.ReadAllText(path);
            File.Delete(path); // before it is used: a note that cannot be removed is not used
            var note = JsonSerializer.Deserialize<Note>(text);
            // Uptime tells a restart from the service merely starting again (an update, a crash).
            if (note?.Pin is not { Length: >= MinPinLength } || uptimeMs >= Minutes * 60_000L) return null;
            var left = note.UntilUtc - nowUtc;
            return left > TimeSpan.Zero && left <= TimeSpan.FromMinutes(Minutes) ? new RestartPass(note.Pin, uptimeMs + (long)left.TotalMilliseconds) : null;
        }
        catch (Exception e) when (e is IOException or JsonException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    private readonly long _untilMs;
    private bool _connected;

    private RestartPass(string pin, long untilMs) => (Pin, _untilMs) = (pin, untilMs);

    internal string Pin { get; }

    internal void Connected() => _connected = true;

    /// <summary>Why the way in must close now; null while it may stay. <paramref name="gone"/>: a phone has just disconnected.</summary>
    internal string? Over(long uptimeMs, bool gone = false) =>
        gone && _connected ? "used" : uptimeMs >= _untilMs ? "expired" : null;
}
