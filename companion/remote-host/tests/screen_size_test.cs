// 换分辨率的规矩（../screen_size.cs，D-255）：不要 Windows，run.sh 在 Docker 里跑。
using Pearnly;

static class ScreenSizeTest
{
    public static void Run(Action<string, bool> Is)
    {
        var screen = new ScreenSize(1920, 1080, 1.25);
        Is("没换过：不动", !screen.Changed(1920, 1080, 1.25));
        Is("同比例换小：也要跟着换，不然点偏", screen.Changed(1280, 720, 1.25));
        Is("只报一次", !screen.Changed(1280, 720, 1.25));
        Is("换比例", screen.Changed(1024, 768, 1.25));
        Is("只换缩放：坐标按缩放算，也要跟着换", screen.Changed(1024, 768, 1.0));
        Is("正在切换、量不到的不算", !screen.Changed(0, 0, 1.0) && !screen.Changed(1024, 768, 0));
        Is("量不到之后没变的，还是没变", !screen.Changed(1024, 768, 1.0));
        Is("竖过来", screen.Changed(768, 1024, 1.0));
        Is("换回原来的", screen.Changed(1920, 1080, 1.25));
    }
}
