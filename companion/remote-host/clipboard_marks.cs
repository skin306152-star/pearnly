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
/// the question goes to a short-lived process of the signed-in user, which looks and answers with its exit code.
/// Only a plain "no marks" lets text out; not started, too slow or anything else counts as not to be sent.
/// </summary>
internal static class ClipboardMarks
{
    internal const string Flag = "--clipboard-marks";
    private const int Clear = 10, Concealed = 11, Unsure = 12;
    private const uint AnswerWithinMs = 3000;

    // ── asked by the host ──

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
        string exe = Environment.ProcessPath ?? "";
        if (exe.Length == 0 || !WTSQueryUserToken((uint)Process.GetCurrentProcess().SessionId, out IntPtr token)) return Unsure;
        IntPtr environment = IntPtr.Zero;
        try
        {
            if (!CreateEnvironmentBlock(out environment, token, false)) return Unsure;
            var start = new StartupInfo { Size = Marshal.SizeOf<StartupInfo>(), Desktop = @"winsta0\default", Flags = 0x80 /* no busy cursor */ };
            var line = new StringBuilder($"\"{exe}\" {Flag} {sequence.ToString(CultureInfo.InvariantCulture)}");
            if (!CreateProcessAsUser(token, exe, line, IntPtr.Zero, IntPtr.Zero, false, CreateNoWindow | CreateUnicodeEnvironment,
                    environment, Path.GetDirectoryName(exe), ref start, out var made)) return Unsure;
            try
            {
                if (WaitForSingleObject(made.Process, AnswerWithinMs) != 0)
                {
                    TerminateProcess(made.Process, Unsure);
                    return Unsure;
                }
                return GetExitCodeProcess(made.Process, out uint code) ? (int)code : Unsure;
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

    // ── the short-lived process ──

    internal static int Run(string[] args)
    {
        try
        {
            int at = Array.IndexOf(args, Flag);
            if (at < 0 || at + 1 >= args.Length || !uint.TryParse(args[at + 1], NumberStyles.None, CultureInfo.InvariantCulture, out uint sequence)) return Unsure;
            int found = GetClipboardSequenceNumber() == sequence ? Look() : Unsure;
            return GetClipboardSequenceNumber() == sequence ? found : Unsure;
        }
        catch
        {
            return Unsure;
        }
    }

    private static int Look()
    {
        for (int tries = 0; !OpenClipboard(IntPtr.Zero); tries++)
        {
            if (tries >= 20) return Unsure;
            Thread.Sleep(25);
        }
        try
        {
            uint format = 0;
            int seen = 0, all = CountClipboardFormats();
            bool text = false;
            var name = new StringBuilder(256);
            while (true)
            {
                format = EnumClipboardFormats(format);
                // Windows can end the list early without an error: "no marks" only when everything there was seen, the text included.
                if (format == 0) return Marshal.GetLastWin32Error() == 0 && text && seen >= all ? Clear : Unsure;
                seen++;
                if (format is 1 or 13) text = true; // CF_TEXT, CF_UNICODETEXT
                if (format < 0xC000) continue; // a standard format, without a name
                name.Clear();
                if (GetClipboardFormatName(format, name, name.Capacity) == 0) return Unsure;
                switch (name.ToString().ToLowerInvariant())
                {
                    case "excludeclipboardcontentfrommonitorprocessing":
                    case "clipboard viewer ignore":
                        return Concealed;
                    case "canincludeinclipboardhistory":
                    case "canuploadtocloudclipboard":
                        if (!SaysYes(GetClipboardData(format))) return Concealed;
                        break;
                }
            }
        }
        finally
        {
            CloseClipboard();
        }
    }

    /// <summary>These two hold a number: 0 means no. One that cannot be read counts as no.</summary>
    private static bool SaysYes(IntPtr held)
    {
        if (held == IntPtr.Zero) return false;
        ulong size = GlobalSize(held).ToUInt64();
        IntPtr at = size == 0 ? IntPtr.Zero : GlobalLock(held);
        if (at == IntPtr.Zero) return false;
        try
        {
            return size >= 4 ? Marshal.ReadInt32(at) != 0 : Marshal.ReadByte(at) != 0;
        }
        finally
        {
            GlobalUnlock(held);
        }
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
    [DllImport("user32.dll")] private static extern uint GetClipboardSequenceNumber();
    [DllImport("user32.dll", SetLastError = true)] private static extern bool OpenClipboard(IntPtr owner);
    [DllImport("user32.dll")] private static extern bool CloseClipboard();
    [DllImport("user32.dll")] private static extern int CountClipboardFormats();
    [DllImport("user32.dll", SetLastError = true)] private static extern uint EnumClipboardFormats(uint format);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "GetClipboardFormatNameW")] private static extern int GetClipboardFormatName(uint format, StringBuilder name, int size);
    [DllImport("user32.dll")] private static extern IntPtr GetClipboardData(uint format);
    [DllImport("kernel32.dll")] private static extern UIntPtr GlobalSize(IntPtr held);
    [DllImport("kernel32.dll")] private static extern IntPtr GlobalLock(IntPtr held);
    [DllImport("kernel32.dll")] private static extern bool GlobalUnlock(IntPtr held);
}
