"""测试机起栈只拿本次的代码迁移（12-23：lab-start 第一遍迁移用的是上一个窗口留在测试机上的源码）。

把 scripts/testenv.sh 与 infrastructure/testenv/run.sh 整条走一遍：ssh / scp / docker 都是 PATH 上的替身，「测试机」是临时目录。
docker 替身在每次会迁移的调用上记下当时挂着的是谁的源码，所以断言的是真实先后，不是读脚本文字。
要 GNU tar / sha256sum / rsync（GitHub 的 Linux 机器都有）；Mac 上没有就跳过，可在 Linux 容器里跑。

No Docker, SSH or test PC.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
APPS = ("pearnly_core", "pearnly_cowork", "pearnly_dms", "pearnly_erp_portal", "pearnly_control")
PATCH = "pearnly_core/pearnly_core/patches.txt"

DOCKER = r'''#!/usr/bin/env bash
all="$*"
seen() { echo "$1 $(cat "$FAKE/opt/live/erp/pearnly_core/pearnly_core/patches.txt" 2>/dev/null || echo image)" >> "$FAKE/migrations"; }
case "$all" in
  *finish-start.py*) seen finish ;;
  *site-init.py*) seen site-init ;;
  *import-test-tenant.py*) seen import ;;
  *"bench --site"*" migrate"*) seen migrate; [[ ! -f "$FAKE/billing-breaks" ]] || exit 1 ;;
  *"config --services"*) printf '%s\n' erp-web erp-worker erp-frontend billing-web ;;
  *"ps -a --format"*) echo 'erp-web running healthy' ;;
  *"--entrypoint sh"*) tar -C "$FAKE/built" -cf - . ;;
  *"billing-web bash -c"*) echo billing.internal ;;
  "volume inspect"*) exit 1 ;;
esac
exit 0
'''
SSH = r'''#!/usr/bin/env bash
cmd="${!#}"
case "$cmd" in
  *"wsl -d "*" -u root -- "*)
    [[ "$cmd" != powershell* ]] || exit 0
    cmd="${cmd#*-u root -- }"
    cmd="${cmd//\/opt\/pearnly-testenv/$FAKE/opt}"; cmd="${cmd//\/mnt\/c\/Users\/codexops\/AppData\/Local\/Temp/$FAKE/win}"
    eval "$cmd" ;;
  *FreePhysicalMemory*) echo 9000 ;;
esac
'''
SCP = r'''#!/usr/bin/env bash
to="${!#}"; from="${@: -2:1}"
[[ ! -f "$FAKE/swap-package" || "$from" != *live* ]] || from="$FAKE/swap-package"
cp "$from" "$FAKE/win/${to##*/}"
'''


def gnu():
    tar = subprocess.run(["tar", "--version"], text=True, capture_output=True).stdout
    return "GNU" in tar and shutil.which("sha256sum") and shutil.which("rsync") and shutil.which("shasum")


@unittest.skipUnless(gnu(), "needs GNU tar, sha256sum, rsync and shasum")
class LabStart(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.fake = Path(folder.name)
        for name in ("bin", "opt", "win", "built", "home", "tmp"):
            (self.fake / name).mkdir()
        for name, text in (("docker", DOCKER), ("ssh", SSH), ("scp", SCP)):
            (self.fake / "bin" / name).write_text(text)
            (self.fake / "bin" / name).chmod(0o755)
        built = self.fake / "built/pearnly_core/pearnly_core/public/pearnly-app"
        built.mkdir(parents=True)
        (built / "index.html").write_text("built in the image")
        # 驱动取一份拷贝：切域名与登记指向换成空的，不碰本机与线上
        self.tool = self.fake / "tool"
        shutil.copytree(ROOT / "infrastructure/testenv", self.tool / "infrastructure/testenv")
        (self.tool / "scripts").mkdir()
        shutil.copy(ROOT / "scripts/testenv.sh", self.tool / "scripts/testenv.sh")
        (self.tool / "scripts/testenv-cloudflare.sh").write_text("exit 0\n")
        (self.tool / "scripts/testenv_pointer.py").write_text("")
        (self.fake / "key").write_text("not a key")
        self.mine, self.other = self.tree("mine"), self.tree("other")
        (self.other / "apps/pearnly_core/pearnly_core/only_other.py").write_text("x = 1\n")
        self.git(self.other, "add", "-A")

    def git(self, tree, *args):
        subprocess.run(["git", "-c", "core.quotepath=off", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=tree, check=True, capture_output=True)

    def tree(self, name):
        tree = self.fake / name
        for app in APPS:
            (tree / "apps" / app / app).mkdir(parents=True)
            (tree / "apps" / app / app / "hooks.py").write_text(f"app = '{name}'\n")
        (tree / "apps" / PATCH).write_text(name + "\n")
        (tree / "apps/pearnly_core/pearnly_core/ชื่อ ไฟล์.txt").write_text(name)
        for part in ("production", "keycloak"):
            (tree / "infrastructure" / part).mkdir(parents=True)
            (tree / "infrastructure" / part / "compose.yml").write_text("services: {}\n")
        self.git(tree, "init", "-q")
        self.git(tree, "add", "-A")
        self.git(tree, "commit", "-qm", "x")
        return tree

    def run_tool(self, tree, *args, **extra):
        self.marks = self.fake / "migrations"
        self.marks.unlink(missing_ok=True)
        env = dict(os.environ, PATH=f"{self.fake}/bin{os.pathsep}{os.environ['PATH']}", FAKE=str(self.fake), HOME=str(self.fake / "home"),
                   TMPDIR=str(self.fake / "tmp"), TESTENV_ROOT=str(self.fake / "opt"), PEARNLY_TESTENV_SRC=str(tree),
                   PEARNLY_TESTENV_IMAGE="example.invalid/frappe@sha256:" + "0" * 64, PEARNLY_TESTENV_PROD_KEY=str(self.fake / "key"),
                   PEARNLY_TESTENV_HOST="test-pc.invalid")
        for key in ("PEARNLY_TESTENV_APP", "PEARNLY_TESTENV_LOCAL_SPA", "PEARNLY_TESTENV_REFRESH"):
            env.pop(key, None)
        env.update(extra)
        done = subprocess.run(["bash", str(self.tool / "scripts/testenv.sh"), *args], env=env, text=True, capture_output=True, timeout=120)
        self.migrated = self.marks.read_text().split("\n")[:-1] if self.marks.exists() else []
        return done

    def lab_start(self, tree):
        # 租户已在测试机上：不走线上导出
        script = self.tool / "scripts/testenv.sh"
        script.write_text(script.read_text().replace('wsl test -s "/var/lib/docker/', 'true "/var/lib/docker/'))
        done = self.run_tool(tree, "lab-start", "erp")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def test_every_migration_of_a_lab_start_runs_on_its_own_source(self):
        self.lab_start(self.other)
        self.assertEqual({line.split()[1] for line in self.migrated}, {"other"})
        self.run_tool(self.other, "down", "erp")
        done = self.lab_start(self.mine)  # 上一个窗口的源码与挂载定义都还在
        self.assertGreaterEqual(len(self.migrated), 4, self.migrated)
        self.assertEqual({line.split()[1] for line in self.migrated}, {"mine"}, self.migrated)
        live = self.fake / "opt/live/erp/pearnly_core/pearnly_core"
        self.assertFalse((live / "only_other.py").exists())
        self.assertTrue((live / "public/pearnly-app/index.html").exists(), "the image's built front end stays")
        self.assertIn("挂着的是本次源码", done.stdout)

    def test_the_same_source_still_migrates_the_books_after_the_volumes_were_put_back(self):
        self.lab_start(self.mine)
        self.lab_start(self.mine)
        self.assertIn("migrate mine", self.migrated, "an old stamp does not prove a restored volume was migrated")

    def test_nothing_migrates_on_someone_elses_source(self):
        self.lab_start(self.other)
        for command in (("up", "erp"), ("finish", "erp"), ("sites", "erp"), ("migrate", "erp", "testerp.pearnly.com"),
                        ("migrate", "billing", "billing.internal")):
            with self.subTest(command):
                done = self.run_tool(self.mine, *command, PEARNLY_TESTENV_APP="erp")
                self.assertEqual(done.returncode, 4, done.stdout + done.stderr)
                self.assertIn("不是本次的", done.stderr)
                self.assertEqual(self.migrated, [])

    def test_a_changed_or_left_over_file_on_the_test_pc_stops_it(self):
        live = self.fake / "opt/live/erp/pearnly_core/pearnly_core"
        self.lab_start(self.mine)
        self.assertEqual(self.run_tool(self.mine, "finish", "erp").returncode, 0)
        (live / "left_over.py").write_text("x = 1\n")
        self.assertEqual(self.run_tool(self.mine, "finish", "erp").returncode, 4)
        (live / "left_over.py").unlink()
        (live / "hooks.py").write_text("app = 'other'\n")
        self.assertEqual(self.run_tool(self.mine, "finish", "erp").returncode, 4)
        self.assertEqual(self.migrated, [])

    def test_a_swapped_package_stops_before_the_stack_starts(self):
        self.lab_start(self.other)
        (self.fake / "swap-package").write_bytes(b"")
        shutil.copy(self.package(self.other), self.fake / "swap-package")
        done = self.run_tool(self.mine, "lab-start", "erp")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("不是本次打的那份", done.stderr)
        self.assertEqual(self.migrated, [])

    def package(self, tree):
        manifest = self.fake / "tmp/pkg"
        manifest.mkdir()
        (manifest / ".pearnly-source.sha256").write_text("")
        (manifest / ".pearnly-source.txt").write_text("other")
        out = self.fake / "other.tgz"
        subprocess.run(["tar", "-czf", str(out), "-C", str(manifest), "."], check=True)
        return out

    def test_source_is_read_only_and_names_what_is_mounted(self):
        self.lab_start(self.other)
        before = (self.fake / "opt/deploy/src-erp/infrastructure/production/compose.yml").stat().st_mtime_ns
        done = self.run_tool(self.mine, "source", "erp")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("**不是**本次源码", done.stdout)
        self.assertIn(str(self.other), done.stdout)
        self.assertEqual(self.migrated, [])
        self.assertEqual((self.fake / "opt/deploy/src-erp/infrastructure/production/compose.yml").stat().st_mtime_ns, before)

    def test_plain_image_still_starts(self):
        done = self.run_tool(self.mine, "up", "erp")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual({line.split()[1] for line in self.migrated}, {"image"})
        self.assertIn("镜像里的代码", done.stdout)

    def test_a_failed_books_migration_is_not_recorded_as_done(self):
        (self.fake / "billing-breaks").write_text("")
        self.lab_start(self.mine)
        self.assertFalse((self.fake / "opt/live/erp.migrate").exists())


class Shell(unittest.TestCase):
    def test_variables_before_chinese_text_are_braced(self):
        """Mac 自带的 bash 3.2 在 UTF-8 终端里把「$src）」读成另一个变量名：set -u 下直接停，否则名字丢掉（12-23）。"""
        for name in ("scripts/testenv.sh", "scripts/maclab.sh", "scripts/testenv-cloudflare.sh", "infrastructure/testenv/run.sh"):
            for number, line in enumerate((ROOT / name).read_text(encoding="utf-8").splitlines(), 1):
                if not line.lstrip().startswith("#"):
                    self.assertIsNone(re.search(r"\$(?:[A-Za-z_][A-Za-z_0-9]*|[0-9])(?=[^\x00-\x7f])", line), f"{name}:{number} write ${{name}}")


class MacLab(unittest.TestCase):
    def test_up_swaps_a_left_over_source_before_anything_migrates(self):
        text = (ROOT / "scripts/maclab.sh").read_text()
        body = text[text.index("\nup() {"):text.index("\nlive_place() {")]
        self.assertLess(body.index('[[ ! -f "$live_override" ]] || live_place'), body.index("dc up -d"))
        self.assertLess(body.index("dc up -d"), body.index("finish 0"))


if __name__ == "__main__":
    unittest.main()
