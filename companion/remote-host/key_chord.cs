// 控制的那头发来的一个键在这台电脑上按哪几下（D-229）。纯规矩，不碰 Windows，测试在 tests/key_chord_test.cs。
namespace Pearnly;

public static class KeyChord
{
    // 协议里的位：1 = Shift，2 = Ctrl，4 = Alt，8 = Windows 键。
    // 上游把 8 当苹果的 ⌘、换成 Ctrl；我们的网页在苹果电脑上自己先把 ⌘ 换成了 Ctrl，发来 8 就是 Windows 键本身。
    private static readonly (uint Bit, ushort Key)[] Held = { (2, 0x11), (1, 0x10), (4, 0x12), (8, 0x5B) };

    public static bool IsModifier(ushort key) => key is >= 0x10 and <= 0x12 or >= 0xA0 and <= 0xA5 or 0x5B or 0x5C;

    /// <summary>按下时先按住辅助键再按这个键；松开时先松这个键，再倒着松辅助键。辅助键自己来的只按它自己。</summary>
    public static List<(ushort Key, bool Down)> Plan(ushort key, bool down, uint modifiers)
    {
        var steps = new List<(ushort, bool)> { (key, down) };
        if (IsModifier(key)) return steps;
        var held = Held.Where(one => (modifiers & one.Bit) != 0).Select(one => (one.Key, down)).ToList();
        if (down) steps.InsertRange(0, held);
        else steps.AddRange(Enumerable.Reverse(held));
        return steps;
    }

    /// <summary>记着还有哪些键没松开：对面断线时照这个松。</summary>
    public static void Track(List<ushort> held, IEnumerable<(ushort Key, bool Down)> steps)
    {
        foreach (var (key, down) in steps)
        {
            held.Remove(key);
            if (down) held.Add(key);
        }
    }
}
