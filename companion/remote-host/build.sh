#!/bin/bash
# 编译被控组件：核心库（Rust）、抓屏库（C++）、看剪贴板标记的小程序（C++）、主程序（C#）、安装包（Inno Setup）。都在 Docker 里交叉编译，不要 Windows。
#   build.sh <套过 apply.py 的源码> <放哪> [core|media|marks|app|package …]   不写步骤就全做
#   build.sh <源码> <放哪> viewer   CC 自带的解码库（不进组件）：放在 <放哪>/viewer/，再拷到 companion/packaging/native
# 中间产物、下载的依赖放在 <放哪>/.cache，再编只编改过的。
set -euo pipefail
src=$(cd "$1" && pwd); mkdir -p "$2/.cache"; out=$(cd "$2" && pwd); shift 2
here=$(cd "$(dirname "$0")" && pwd)
version=$(tr -d '[:space:]' < "$here/VERSION")
[ $# -gt 0 ] || set -- core media marks app package

RUST=rust@sha256:ee8a3230f0354f37138a93947f3e75893448215e160623e125340aa2da114b1d
DOTNET=mcr.microsoft.com/dotnet/sdk@sha256:1b955f179b02df4f0eb5fadedaa898cbe44d620a64aab52eec72c8e91d1355b5
INNO=amake/innosetup@sha256:26a5d82c288fb243aacb5919e528fe3a35a11ec510cbcd79131b32d2c28a2d19
MINGW=llvm-mingw-20261215-ucrt-ubuntu-22.04-$(uname -m | sed 's/arm64/aarch64/')
MINGW_SHA256_aarch64=8285046ceb5fb848bcdb8db2bdaef075725453b128ab339f8d4498140dd62eb5

toolchain() {
  [ -d "$out/.cache/$MINGW" ] && return
  curl -fsSL -o "$out/.cache/$MINGW.tar.xz" "https://github.com/mstorsjo/llvm-mingw/releases/download/20261215/$MINGW.tar.xz"
  case $MINGW in
    *aarch64) echo "$MINGW_SHA256_aarch64  $out/.cache/$MINGW.tar.xz" | shasum -a 256 -c - ;;
    *) echo "这种机器的工具链还没登记校验值"; exit 1 ;;
  esac
  tar -xJf "$out/.cache/$MINGW.tar.xz" -C "$out/.cache"
}
rust() { docker run --rm --cpus "${CPUS:-6}" -m 8g -v "$src":/src -v "$out":/out -e "PATH=/out/.cache/$MINGW/bin:/usr/local/cargo/bin:/usr/bin:/bin" "$RUST" bash -euc "$1" </dev/null; }

for step in "$@"; do
  case $step in
    core)
      toolchain
      rust 'export CARGO_HOME=/out/.cache/cargo CARGO_TARGET_DIR=/out/.cache/target CARGO_TARGET_X86_64_PC_WINDOWS_GNULLVM_LINKER=x86_64-w64-mingw32-clang CC_x86_64_pc_windows_gnullvm=x86_64-w64-mingw32-clang AR_x86_64_pc_windows_gnullvm=llvm-ar
        rustup target add x86_64-pc-windows-gnullvm; cd /src
        cargo rustc --locked -p openuu-core --release --lib --crate-type cdylib --target x86_64-pc-windows-gnullvm
        cp $CARGO_TARGET_DIR/x86_64-pc-windows-gnullvm/release/openuu_core.dll /out/cc_remote_core.dll' ;;
    media)
      toolchain
      rust 'x86_64-w64-mingw32-clang++ -O3 -std=c++17 -shared -DUNICODE -D_UNICODE /src/apps/windows/native/openuu_win_media.cpp -o /out/cc_remote_media.dll \
        -lmfplat -lmf -lmfuuid -ld3d11 -ldxgi -ldwmapi -lgdi32 -luser32 -lole32 -loleaut32 -lstrmiids -lwinmm -luuid -static-libgcc -static-libstdc++ -Wl,-Bstatic -lwinpthread -Wl,-Bdynamic' ;;
    viewer)
      toolchain
      mkdir -p "$out/viewer"; cp "$here/viewer_nv12.cpp" "$out/.cache/"
      rust 'x86_64-w64-mingw32-clang++ -O3 -std=c++17 -shared -DUNICODE -D_UNICODE -I/src/apps/windows/native /out/.cache/viewer_nv12.cpp -o /out/viewer/cc_remote_media.dll \
        -lmfplat -lmf -lmfuuid -ld3d11 -ldxgi -ldwmapi -lgdi32 -luser32 -lole32 -loleaut32 -lstrmiids -lwinmm -luuid -static-libgcc -static-libstdc++ -Wl,-Bstatic -lwinpthread -Wl,-Bdynamic' ;;
    marks)
      toolchain
      cp "$here/clipboard_marks.cpp" "$out/.cache/"
      rust 'x86_64-w64-mingw32-clang++ -O2 -std=c++17 -municode -mwindows -DUNICODE -D_UNICODE /out/.cache/clipboard_marks.cpp -o /out/clipboard_marks.exe \
        -luser32 -static -s' ;;
    app)
      rm -rf "$out/app"
      docker run --rm --cpus 3 -m 4g -v "$src":/src -v "$out":/out -e DOTNET_CLI_TELEMETRY_OPTOUT=1 -e NUGET_PACKAGES=/out/.cache/nuget "$DOTNET" bash -euc '
        cd /src/apps/windows/OpenUUApp; dotnet publish OpenUUApp.csproj -c Release -r win-x64 --self-contained true -p:EnableWindowsTargeting=true -p:DebugType=none -o /out/app' </dev/null ;;
    package)
      cp "$out/cc_remote_core.dll" "$out/cc_remote_media.dll" "$out/clipboard_marks.exe" "$out/app/"
      docker run --rm --platform linux/amd64 --cpus 4 -m 6g -v "$here/..":/work/companion:ro -v "$out":/out "$INNO" /DPublishDir=Z:/out/app /DOutputDir=Z:/out /work/companion/remote-host/installer.iss </dev/null
      python3 - "$out/CC-Remote-Control-$version.exe" "$version" "$out/remote.json" <<'PY'
import hashlib, json, pathlib, sys
made, version, manifest = pathlib.Path(sys.argv[1]), sys.argv[2], pathlib.Path(sys.argv[3])
body = made.read_bytes()
manifest.write_text(json.dumps({"version": version, "url": "https://pearnly.com/downloads/companion/" + made.name,
                                "sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}, indent=2) + "\n")
print(made.name, len(body))
PY
      ;;
    *) echo "不认识的步骤：$step"; exit 2 ;;
  esac
  echo "$step 好了"
done
