// CC 里看另一台电脑用的解码库（companion remote_control/viewer.py）：上游的解码库原样编进来，另加一个把画面按 NV12 取走的函数。
// 解码器出来的就是 NV12；以前先换成 BGRA 再送进网页，一张大了 2.7 倍，光送就占掉大半时间（D-208）。
// 只编进 CC 自带的那一份（build.sh 的 viewer 一步），被控组件的 media 不变。
#include "openuu_win_media.cpp"

namespace {

void copy_rows(uint8_t *to, const uint8_t *from, size_t pitch, size_t width, int32_t rows) {
    for (int32_t row = 0; row < rows; ++row) std::memcpy(to + width * row, from + pitch * row, width);
}

void copy_planes(const OpenUUWinDecoder *dec, uint8_t *out, const uint8_t *luma, size_t luma_pitch, const uint8_t *chroma, size_t chroma_pitch) {
    const size_t width = static_cast<size_t>(dec->frameW);
    copy_rows(out, luma, luma_pitch, width, dec->frameH);
    copy_rows(out + width * dec->frameH, chroma, chroma_pitch, width, dec->frameH / 2);
}

} // namespace

/// Copy the most recently decoded frame as tightly packed NV12 (luma rows, then interleaved chroma rows, each `width` bytes).
/// Returns 1 = video range, 2 = full range, -1 = no frame, -2 = buffer too small, -3 = the graphics card did not give it back,
/// -4 = odd size (take it as BGRA instead).
extern "C" OPENUU_MEDIA_API int32_t cc_decoder_copy_last_nv12(OpenUUWinDecoder *dec, uint8_t *out, int32_t capacity) {
    if (!dec || !out || dec->frameW <= 0 || dec->frameH <= 0) return -1;
    if ((dec->frameW | dec->frameH) & 1) return -4;
    if (capacity < static_cast<int64_t>(dec->frameW) * dec->frameH * 3 / 2) return -2;
    const size_t left = static_cast<size_t>(dec->cropX), top = static_cast<size_t>(dec->cropY);   // 上游已经取成双数
    const int32_t done = dec->fullRange ? 2 : 1;

    if (dec->lastFrameInStagingTex) {
        if (!dec->d3dStagingTex) return -1;
        ScopedDxgiDeviceLock lock(dec);
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        if (!lock.context || FAILED(lock.context->Map(dec->d3dStagingTex.Get(), 0, D3D11_MAP_READ, 0, &mapped)) || !mapped.pData) return -3;
        const bool fits = mapped.RowPitch >= left + dec->frameW && dec->d3dStagingH >= top + dec->frameH;
        if (fits) {
            const uint8_t *base = static_cast<const uint8_t *>(mapped.pData);
            const size_t pitch = mapped.RowPitch;
            copy_planes(dec, out, base + pitch * top + left, pitch, base + pitch * (dec->d3dStagingH + top / 2) + left, pitch);
        }
        lock.context->Unmap(dec->d3dStagingTex.Get(), 0);
        return fits ? done : -3;
    }

    if (dec->lastNv12.empty() || dec->lastYStride < dec->frameW || dec->lastUvStride < dec->frameW) return -1;
    const size_t luma = static_cast<size_t>(dec->lastYStride) * top + left;
    const size_t chroma = dec->lastUvOffset + static_cast<size_t>(dec->lastUvStride) * (top / 2) + left;
    if (dec->lastNv12.size() < luma + static_cast<size_t>(dec->lastYStride) * (dec->frameH - 1) + dec->frameW ||
        dec->lastNv12.size() < chroma + static_cast<size_t>(dec->lastUvStride) * (dec->frameH / 2 - 1) + dec->frameW) return -1;
    copy_planes(dec, out, dec->lastNv12.data() + luma, dec->lastYStride, dec->lastNv12.data() + chroma, dec->lastUvStride);
    return done;
}
