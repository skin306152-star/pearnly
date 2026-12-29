// 组合键的规矩（../key_chord.cs，D-229）：不要 Windows，run.sh 在 Docker 里跑。
using Pearnly;

static class KeyChordTest
{
    const ushort Ctrl = 0x11, Shift = 0x10, Alt = 0x12, Win = 0x5B, D = 0x44, V = 0x56, Tab = 0x09, Right = 0x27, Del = 0x2E;

    public static void Run(Action<string, bool> Is)
    {
        void Same(string what, ushort key, uint modifiers, params ushort[] held)
        {
            var down = held.Select(one => (one, true)).Append((key, true));
            var up = held.Reverse().Select(one => (one, false)).Prepend((key, false));
            Is(what, KeyChord.Plan(key, true, modifiers).SequenceEqual(down) && KeyChord.Plan(key, false, modifiers).SequenceEqual(up));
        }
        Same("Windows + D 是 Windows 键，不是 Ctrl", D, 8, Win);
        Same("Windows + V", V, 8, Win);
        Same("Windows + Tab（所有窗口）", Tab, 8, Win);
        Same("Windows + Shift + 右（换屏）", Right, 9, Shift, Win);
        Same("Ctrl + Windows + D（新桌面）", D, 10, Ctrl, Win);
        Same("Ctrl + V 照旧", V, 2, Ctrl);
        Same("Ctrl + Alt + Delete 照旧", Del, 6, Ctrl, Alt);
        Same("四个都按着", D, 15, Ctrl, Shift, Alt, Win);
        Same("什么都没按着", D, 0);
        foreach (ushort key in new ushort[] { 0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C })
            Same($"辅助键 {key:X} 自己来的只按它自己", key, 15);
        var left = new List<ushort>();
        KeyChord.Track(left, KeyChord.Plan(D, true, 8));
        KeyChord.Track(left, KeyChord.Plan(D, true, 8));
        Is("按到一半断线：知道 Windows 键和 D 还按着，重复按的只记一次", left.SequenceEqual(new[] { Win, D }));
        KeyChord.Track(left, KeyChord.Plan(D, false, 8));
        Is("松开了就不再记着", left.Count == 0);
        // 每一下按住的都有松开：对面不会卡着键
        Is("每种组合按下的都松开", Enumerable.Range(0, 256).All(mods =>
            KeyChord.Plan(D, true, (uint)mods).Select(one => one.Key).Order().SequenceEqual(KeyChord.Plan(D, false, (uint)mods).Select(one => one.Key).Order())));
    }
}
