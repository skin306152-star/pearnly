namespace Pearnly;

/// <summary>连着的时候对面换了分辨率或缩放没有（D-255）。上游只在连上时量一次：换了以后画面照旧尺寸拉伸，鼠标也照旧尺寸算，点到别处去。
/// 量不到的（正在切换）不算，下一轮再看；没换过就什么都不动。</summary>
internal sealed class ScreenSize(int width, int height, double scale)
{
    private (int W, int H, double Scale) _seen = (width, height, scale);

    public bool Changed(int width, int height, double scale)
    {
        if (width <= 0 || height <= 0 || scale <= 0.1 || _seen == (width, height, scale)) return false;
        _seen = (width, height, scale);
        return true;
    }
}
