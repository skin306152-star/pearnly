"""远程控制（ADR-030）用的 OpenUU 那几个文件：不连上游作者的任何服务器、不存身份、许可证带着；手机解密与电脑加密是同一套参数。"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WEB = ROOT / "frontend/assistant/src"
VENDOR = WEB / "vendor/openuu"
SEAL = ROOT / "companion/src/companion/remote_control/seal.py"


def code(path):
    """去掉整行注释（来源说明里可以提到上游）。"""
    return "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith(("//", "*", "/*")))


class Vendor(unittest.TestCase):
    def test_no_upstream_server_and_no_stored_identity(self):
        for path in sorted(VENDOR.glob("*.js")):
            text = code(path)
            self.assertNotIn("1kb.ren", text, path.name)
            self.assertNotIn("localStorage", text, path.name)
            self.assertNotIn("enable_public_fallback: true", text, path.name)
        self.assertIn("enable_public_fallback: false", code(VENDOR / "transport.js"))
        self.assertNotIn(b"1kb.ren", (VENDOR / "pkg/openuu_web_bg.wasm").read_bytes())

    def test_the_licence_travels_with_the_code(self):
        self.assertIn("MIT License", (VENDOR / "LICENSE").read_text(encoding="utf-8"))
        self.assertIn("v0.13.0", (VENDOR / "NOTICE.md").read_text(encoding="utf-8"))

    def test_only_the_link_and_the_screen_use_it(self):
        users = {str(path.relative_to(WEB)) for path in WEB.rglob("*.ts*") if "vendor" not in path.parts
                 and "@/vendor/openuu" in path.read_text(encoding="utf-8")}
        self.assertEqual(users, {"lib/remote-link.ts", "lib/remote-typing.ts", "components/remote/control.tsx"})
        # 打字那份只有画面这一包用：首页不会因为它把上游代码一起带上
        typing = {str(path.relative_to(WEB)) for path in WEB.rglob("*.ts*") if "@/lib/remote-typing" in path.read_text(encoding="utf-8")}
        self.assertEqual(typing, {"components/remote/control.tsx"})
        # 画面这一包进了一台电脑才加载：只有动态 import，没有谁静态引用它
        self.assertIn('const loadControl = () => import("@/components/remote/control");', (WEB / "components/remote/control-host.tsx").read_text(encoding="utf-8"))
        for path in WEB.rglob("*.ts*"):
            self.assertNotRegex(path.read_text(encoding="utf-8"), r'(?m)^(import|export) (?!type )[^;]*from "@/components/remote/control"', path.name)

    def test_both_ends_use_the_same_sealing(self):
        page, computer = (WEB / "lib/remote.ts").read_text(encoding="utf-8"), SEAL.read_text(encoding="utf-8")
        info = re.search(r'INFO = b"([^"]+)"', computer).group(1)
        self.assertIn(f'info: text.encode("{info}")', page)
        for word in ("HKDF", "SHA-256", "AES-GCM", "P-256", "additionalData: text.encode(session)", "salt: text.encode(session)"):
            self.assertIn(word, page)
        self.assertIn("ec.SECP256R1()", computer)
        self.assertIn("salt=session.encode", computer)


if __name__ == "__main__":
    unittest.main()
