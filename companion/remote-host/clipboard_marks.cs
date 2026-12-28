using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace Pearnly;

/// <summary>
/// Is what is on the clipboard marked by the program that copied it as not to be kept anywhere (a password)?
/// The host runs as SYSTEM, and Windows does not show a SYSTEM process the formats programs name themselves, without saying so (D-196):
/// the question goes to clipboard_marks.exe, started as the signed-in user, which looks and answers with its exit code.
/// Only a plain "no marks" lets text out; not started, too slow or anything else counts as not to be sent.
/// </summary>
internal static class ClipboardMarks
{
    private const int Clear = 10, Concealed = 11, Unsure = 12; // the same as in clipboard_marks.cpp
    private const uint AnswerWithinMs = 3000;

    private static readonly object Gate = new();
    private static uint _asked;
    private static bool _pending;
    private static bool _clear;
    private static bool _asking;

    /// <summary>May the text the clipboard holds under this sequence number go out? Null while the answer is on its way.</summary>
    internal static bool? MaySend(uint sequence)
    {
        lock (Gate)
        {
            if (_asked == sequence) return _pending ? null : _clear;
            _asked = sequence;
            _pending = true;
            _clear = false;
            if (_asking) return null; // one at a time: the one asking goes on with the newest
            _asking = true;
        }
        _ = Task.Run(AskUntilAnswered);
        return null;
    }

    private static void AskUntilAnswered()
    {
        while (true)
        {
            uint sequence;
            lock (Gate) sequence = _asked;
            int answer = AskQuietly(sequence);
            if (answer != Clear && answer != Concealed) answer = AskQuietly(sequence); // a slow first start
            lock (Gate)
            {
                if (_asked != sequence) continue; // something newer was copied meanwhile
                _clear = answer == Clear;
                _pending = false;
                _asking = false;
                return;
            }
        }
    }

    private static int AskQuietly(uint sequence)
    {
        try
        {
            return Ask(sequence);
        }
        catch
        {
            return Unsure;
        }
    }

    private static int Ask(uint sequence)
    {
        string exe = Path.Combine(AppContext.BaseDirectory, "clipboard_marks.exe");
        if (!WTSQueryUserToken((uint)Process.GetCurrentProcess().SessionId, out IntPtr token)) return CouldNotAsk("no signed-in user");
        IntPtr environment = IntPtr.Zero;
        try
        {
            if (!CreateEnvironmentBlock(out environment, token, false)) return CouldNotAsk("no environment");
            var start = new StartupInfo { Size = Marshal.SizeOf<StartupInfo>(), Desktop = @"winsta0\default", Flags = 0x80 /* no busy cursor */ };
            var line = new StringBuilder($"\"{exe}\" {sequence.ToString(CultureInfo.InvariantCulture)}");
            if (!CreateProcessAsUser(token, exe, line, IntPtr.Zero, IntPtr.Zero, false, CreateNoWindow | CreateUnicodeEnvironment,
                    environment, Path.GetDirectoryName(exe), ref start, out var made)) return CouldNotAsk("not started");
            try
            {
                if (WaitForSingleObject(made.Process, AnswerWithinMs) != 0)
                {
                    TerminateProcess(made.Process, Unsure);
                    return CouldNotAsk("too slow", withError: false);
                }
                if (!GetExitCodeProcess(made.Process, out uint code)) return CouldNotAsk("no answer");
                if (code is Clear or Concealed) _said = "";
                else if (GetClipboardSequenceNumber() == sequence) return CouldNotAsk($"answered 0x{code:X}", withError: false); // it crashed, or could not tell; copied over meanwhile is nothing to note
                return (int)code;
            }
            finally
            {
                CloseHandle(made.Thread);
                CloseHandle(made.Process);
            }
        }
        finally
        {
            if (environment != IntPtr.Zero) DestroyEnvironmentBlock(environment);
            CloseHandle(token);
        }
    }

    private static string _said = "";

    /// <summary>Written down once, not at every copy: while this lasts, no text leaves the computer.</summary>
    private static int CouldNotAsk(string why, bool withError = true)
    {
        if (withError) why += $" (Win32={Marshal.GetLastWin32Error()})";
        if (_said != why) OpenUU.Service.OpenUUServiceConstants.AppendSupervisorLog($"What was copied is not sent, its marks could not be looked at: {why}.");
        _said = why;
        return Unsure;
    }

    private const uint CreateNoWindow = 0x08000000, CreateUnicodeEnvironment = 0x00000400;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct StartupInfo
    {
        public int Size;
        public string? Reserved;
        public string? Desktop;
        public string? Title;
        public int X, Y, XSize, YSize, XCountChars, YCountChars, FillAttribute, Flags;
        public short ShowWindow, Reserved2Size;
        public IntPtr Reserved2, StdInput, StdOutput, StdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInformation
    {
        public IntPtr Process, Thread;
        public uint ProcessId, ThreadId;
    }

    [DllImport("user32.dll")] private static extern uint GetClipboardSequenceNumber();
    [DllImport("wtsapi32.dll", SetLastError = true)] private static extern bool WTSQueryUserToken(uint session, out IntPtr token);
    [DllImport("userenv.dll", SetLastError = true)] private static extern bool CreateEnvironmentBlock(out IntPtr environment, IntPtr token, bool inherit);
    [DllImport("userenv.dll")] private static extern bool DestroyEnvironmentBlock(IntPtr environment);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true, EntryPoint = "CreateProcessAsUserW")]
    private static extern bool CreateProcessAsUser(IntPtr token, string application, StringBuilder commandLine, IntPtr processAttributes, IntPtr threadAttributes,
        bool inheritHandles, uint flags, IntPtr environment, string? directory, ref StartupInfo start, out ProcessInformation made);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool GetExitCodeProcess(IntPtr process, out uint code);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool TerminateProcess(IntPtr process, uint code);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool CloseHandle(IntPtr handle);
}
