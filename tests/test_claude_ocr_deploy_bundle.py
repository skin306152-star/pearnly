"""甲骨文 claude-ocr 服务的构建包（``scripts/claude-ocr/deploy.sh``）要带上 ``pearnly_core.claude_ocr`` 用到的全部共用层包。

2026-10-27：票面自洽表（``claude_ocr.consistency``）引用了 ``pearnly_core.tax_documents``，部署脚本没带，甲骨文服务一部署就会导入失败；
生产识别平时走甲骨文那份引擎，所以只换生产镜像、不重新部署甲骨文，新自检也不生效。这里按源码里的 import 核对，不靠人记。

2026-12-06：原件核对（``originals.checks``）改成能按路径读（ADR-028）后多引用了 ``originals.local_file``，部署脚本的原件层清单没带，
甲骨文一重建，所有原件的检查（网页直传确认、LINE / CC 交来的存原件）都导入失败，12-08 岳父的单据附件全部传不上。
原件层按文件挑着带，所以这里另从服务入口起逐层跟 ``pearnly_core.originals`` 的 import（含函数里的），清单少一个就失败。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLAUDE_OCR = ROOT / "apps/pearnly_core/pearnly_core/claude_ocr"
DEPLOY = (ROOT / "scripts/claude-ocr/deploy.sh").read_text()
IMPORT = re.compile(r"^\s*(?:from\s+pearnly_core(?:\.(\w+)[\w.]*)?\s+import\s+([\w ,]+)|import\s+pearnly_core\.(\w+))", re.M)
# 服务里不需要、也不该带的：client.py 在生产站点上调服务，用到的 Frappe 侧模块不进服务（服务入口是 server.py / engine.py）
SITE_ONLY = {"client.py"}
ORIGINALS = ROOT / "apps/pearnly_core/pearnly_core/originals"
ORIGINALS_IMPORT = re.compile(r"^\s*(?:from\s+pearnly_core\.originals\s+import\s+([\w ,]+)|from\s+pearnly_core\.originals\.(\w+)\s+import"
                              r"|import\s+pearnly_core\.originals\.(\w+))", re.M)
SHIPPED_ORIGINALS = re.compile(r"^for f in ([\w ]+); do cp \"\$root/apps/pearnly_core/pearnly_core/originals/", re.M)


def shipped_originals():
    found = SHIPPED_ORIGINALS.search(DEPLOY)
    return set(found.group(1).split()) if found else set()


def originals_needed():
    """服务入口（serve.py）与引擎用到的原件层模块，逐层跟 import（含函数体里的延迟导入）。"""
    sources = [ROOT / "infrastructure/claude-ocr/serve.py", *(p for p in CLAUDE_OCR.glob("*.py") if p.name not in SITE_ONLY)]
    needed, queue = {"__init__"}, []
    def scan(path):
        for names, sub, plain in ORIGINALS_IMPORT.findall(path.read_text()):
            for module in ([n.split()[0] for n in names.split(",") if n.strip()] if names else [sub or plain]):
                if module and module not in needed:
                    needed.add(module)
                    queue.append(module)
    for path in sources:
        scan(path)
    while queue:
        scan(ORIGINALS / f"{queue.pop()}.py")
    return needed


def needed():
    packages = set()
    for path in CLAUDE_OCR.glob("*.py"):
        if path.name in SITE_ONLY:
            continue
        for sub, names, plain in IMPORT.findall(path.read_text()):
            if plain:
                packages.add(plain)
            elif sub:
                packages.add(sub)
            else:
                packages.update(name.strip() for name in names.split(","))
    return packages - {"claude_ocr"}


class Bundle(unittest.TestCase):
    def test_every_shared_package_claude_ocr_imports_is_shipped(self):
        for package in sorted(needed()):
            with self.subTest(package):
                shipped = f"pearnly_core/pearnly_core/{package}\"" in DEPLOY or f"pearnly_core/pearnly_core/{package}/" in DEPLOY \
                    or f"pearnly_core/pearnly_core/{package} " in DEPLOY
                self.assertTrue(shipped, f"scripts/claude-ocr/deploy.sh 没带 pearnly_core.{package}")

    def test_every_originals_module_the_service_imports_is_shipped(self):
        missing = originals_needed() - shipped_originals()
        self.assertFalse(missing, f"scripts/claude-ocr/deploy.sh 原件层清单没带: {sorted(missing)}")

    def test_the_originals_walk_follows_lazy_imports(self):
        self.assertIn("local_file", originals_needed())  # checks.inspect 函数体里导入

    def test_cloud_run_ships_the_modules_the_file_checks_import(self):
        """谷歌路线的识别镜像也逐个文件挑着带原件层：检查、取页用到的同样一个不能少（12-22）。"""
        shipped = (ROOT / "infrastructure/cloud-run/cowork-ocr.Dockerfile").read_text()
        for module in ("rules", "checks", "local_file", "frames"):
            self.assertIn(f"originals/{module}.py", shipped)

    def test_the_consistency_table_dependency_is_found(self):
        self.assertIn("tax_documents", needed())


if __name__ == "__main__":
    unittest.main()
