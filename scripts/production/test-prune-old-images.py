#!/usr/bin/env python3
"""收旧镜像（prune-old-images.sh）：留最近几份、在用的、记着的、点名的；离线，用假的 docker。"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "prune-old-images.sh"
REPO = "ghcr.io/skin306152-star/pearnly/frappe"
DOCKER = '''#!/usr/bin/env python3
import json, os, sys
state = json.load(open(os.environ["FAKE"])); args = sys.argv[1:]
image = lambda name: next((i for i in state["images"] if name in (i["id"], i["name"])), None)
if args[:2] == ["image", "ls"] and "--digests" in args:
    print("\\n".join(i["name"] for i in state["images"]))
elif args[:2] == ["image", "ls"]:
    print("\\n".join(i["id"] for i in state["images"]))
elif args[:2] == ["image", "inspect"]:
    form, found = args[3], [image(name) for name in args[4:]]
    if None in found or any(i["name"] in state.get("unread", ()) and i["name"] in args for i in found): sys.exit(1)
    for i in found:
        print(f'{i["at"]} {i["id"]}' if "Created" in form else i["name"] if "RepoTags" in form else i["id"])
elif args[0] == "ps":
    print("\\n".join(state["used"]))
elif args[0] == "inspect":
    print("\\n".join(args[3:]))
elif args[:2] == ["image", "rm"]:
    if args[2] in state["stuck"]: sys.exit(1)
    state["images"] = [i for i in state["images"] if i["name"] != args[2]]
    json.dump(state, open(os.environ["FAKE"], "w"))
else:
    sys.exit(9)
'''


def name(number):
    return f"{REPO}@sha256:{number:064x}"


class PruneOldImages(unittest.TestCase):
    def run_prune(self, *keep, count=20, used=(), recorded=(), stuck=(), unread=()):
        """第 n 份镜像生成于第 n 天；返回 (退出码, 剩下的编号, 输出)。"""
        with tempfile.TemporaryDirectory() as folder:
            root, fake = Path(folder), Path(folder, "state.json")
            (root / "docker").write_text(DOCKER)
            (root / "docker").chmod(0o755)
            fake.write_text(json.dumps({"images": [{"id": f"id{n:03}", "name": name(n), "at": f"2026-12-{n:02}T00:00:00Z"} for n in range(1, count + 1)],
                                        "used": [f"id{n:03}" for n in used], "stuck": [name(n) for n in stuck], "unread": [name(n) for n in unread]}))
            for number in recorded:
                (root / "active-image-erp.json").write_text(json.dumps([name(number)]))
            result = subprocess.run(["bash", str(SCRIPT), *map(name, keep)], capture_output=True, text=True, env={
                **os.environ, "PATH": f"{root}{os.pathsep}{os.environ['PATH']}", "FAKE": str(fake), "PEARNLY_DEPLOY_ROOT": folder})
            return result.returncode, [int(i["id"][2:]) for i in json.loads(fake.read_text())["images"]], result.stdout + result.stderr

    def test_keeps_the_newest_ten_and_everything_in_use_recorded_or_named(self):
        code, left, out = self.run_prune(4, used=(1,), recorded=(3,))
        self.assertEqual((code, left), (0, [1, 3, 4, *range(11, 21)]), out)
        self.assertIn("removed 7, failed 0, 13 left", out)

    def test_a_record_that_cannot_be_read_removes_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            root, fake = Path(folder), Path(folder, "state.json")
            (root / "docker").write_text(DOCKER)
            (root / "docker").chmod(0o755)
            state = {"images": [{"id": f"id{n:03}", "name": name(n), "at": f"2026-12-{n:02}T00:00:00Z"} for n in range(1, 21)], "used": [], "stuck": []}
            fake.write_text(json.dumps(state))
            (root / "active-image-erp.json").mkdir()   # 在、但读不出
            result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env={
                **os.environ, "PATH": f"{root}{os.pathsep}{os.environ['PATH']}", "FAKE": str(fake), "PEARNLY_DEPLOY_ROOT": folder})
            self.assertEqual((result.returncode, json.loads(fake.read_text())), (1, state), result.stdout + result.stderr)

    def test_a_named_image_that_is_here_but_unreadable_removes_nothing(self):
        code, left, out = self.run_prune(4, unread=(4,))
        self.assertEqual((code, left), (1, list(range(1, 21))), out)
        self.assertEqual(self.run_prune(99)[:2], (0, list(range(11, 21))), "one that is not on this host has nothing to keep")

    def test_nothing_to_remove(self):
        self.assertEqual(self.run_prune(count=6)[:2], (0, list(range(1, 7))))

    def test_one_that_cannot_be_removed_is_reported_and_the_rest_still_go(self):
        code, left, out = self.run_prune(stuck=(2,))
        self.assertEqual((code, left), (1, [2, *range(11, 21)]), out)


if __name__ == "__main__":
    unittest.main()
