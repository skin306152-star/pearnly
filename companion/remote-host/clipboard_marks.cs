using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace Pearnly;

/// <summary>
/// Is what is on the clipboard marked by the program that copied it as not to be kept anywhere (a password)?
/// Asks Windows itself for the names on the clipboard: asked through the .NET data object, this service never saw the marks (D-196).
/// Whatever cannot be told is Unsure, and nothing is sent.
/// </summary>
internal static class ClipboardMarks
{
    internal enum Seen { Clear, Concealed, Unsure }

    internal static Seen Look()
    {
        for (int tries = 0; !OpenClipboard(IntPtr.Zero); tries++)
        {
            if (tries >= 5) return Seen.Unsure;
            Thread.Sleep(10);
        }
        try
        {
            uint format = 0;
            var name = new StringBuilder(256);
            while (true)
            {
                Marshal.SetLastSystemError(0);
                format = EnumClipboardFormats(format);
                if (format == 0) return Marshal.GetLastWin32Error() == 0 ? Seen.Clear : Seen.Unsure;
                if (format < 0xC000) continue; // a standard format, without a name
                name.Clear();
                if (GetClipboardFormatName(format, name, name.Capacity) == 0) return Seen.Unsure;
                switch (name.ToString().ToLowerInvariant())
                {
                    case "excludeclipboardcontentfrommonitorprocessing":
                    case "clipboard viewer ignore":
                        return Seen.Concealed;
                    case "canincludeinclipboardhistory":
                    case "canuploadtocloudclipboard":
                        if (!SaysYes(GetClipboardData(format))) return Seen.Concealed;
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
        ulong size = GlobalSize(held);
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

    [DllImport("user32.dll", SetLastError = true)] private static extern bool OpenClipboard(IntPtr owner);
    [DllImport("user32.dll")] private static extern bool CloseClipboard();
    [DllImport("user32.dll", SetLastError = true)] private static extern uint EnumClipboardFormats(uint format);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "GetClipboardFormatNameW")] private static extern int GetClipboardFormatName(uint format, StringBuilder name, int size);
    [DllImport("user32.dll")] private static extern IntPtr GetClipboardData(uint format);
    [DllImport("kernel32.dll", EntryPoint = "GlobalSize")] private static extern UIntPtr GlobalSizeRaw(IntPtr held);
    [DllImport("kernel32.dll")] private static extern IntPtr GlobalLock(IntPtr held);
    [DllImport("kernel32.dll")] private static extern bool GlobalUnlock(IntPtr held);
    private static ulong GlobalSize(IntPtr held) => GlobalSizeRaw(held).ToUInt64();
}
