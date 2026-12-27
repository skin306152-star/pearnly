#!/usr/bin/env python3
"""Fail the activation when the server's deploy tooling is not this image's copy.

为什么要有它（2026-09-20 实际踩到）：一次发布其实是两半 —— 镜像是**按产品组**激活的，
而 `/opt/pearnly/deploy` 下那套宿主脚本（开户步骤、compose 定义、容量检查…）是**另一份拷贝**。
两份不同源时当时不会报错：站点在跑新代码、开户还在用旧脚本（或者反过来），
要等下一次开户或某次 `compose up -d` 才以很奇怪的方式暴露出来。

所以把"两份同源"变成激活的前置条件：只比部署拷贝真正包含的目录
（`infrastructure/production/`、`infrastructure/keycloak/themes/` 与 `scripts/production/`），逐文件比内容和可执行位，
缺文件、内容不同、多出不属于这一版的文件都直接失败，并打印差异。

旧文件（这一版没有、上一版留下的；`docker cp` 只加不删，12-26 登录页样式一改名部署就停在这里）：
- 部署脚本与定义：同步工具时用 `--retire <目录>` 移走再核对。还被宿主机的定时任务、服务或 SSH 授权指着的不移，照旧拦下——
  改名要先改那一处；
- 登录主题：登录服务重启前，正在跑的旧登录页还在引用旧样式，所以这时只提示、不算不同源；基础层激活在重启它之前
  用 `--retire-themes <目录>` 移走。
移走的放进 <目录>/tools、<目录>/themes，各只留最近一次的（再有旧文件时整个换掉），不会越攒越多。

用法：
  check-deploy-image.py <image> <deploy-root> [--retire <目录>]
  check-deploy-image.py <image> <deploy-root> --retire-themes <目录>    只移走登录主题的旧文件，不核对
  check-deploy-image.py --describe <源码目录>                          打印这份部署工具的文件清单（JSON，演练用）
  check-deploy-image.py --manifest <deploy-root>                       标准输入给清单，只读预告同步时会做什么、哪里会停
"""
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# 登录主题：生产 compose 从部署拷贝挂给 Keycloak（2026-10-11 起随镜像带来，之前靠手工上传，pearnly-ai 一直缺）
PAYLOAD = ("infrastructure/production", "infrastructure/keycloak/themes", "scripts/production")
THEMES = "infrastructure/keycloak/themes/"
CONTAINER = "pearnly-deploy-check"
# 宿主机上按绝对路径指着部署拷贝里某个文件的地方：指着的文件不能移走
HOST_REFERENCES = ("etc/systemd/system/*.service", "etc/cron.d/*", "etc/crontab", "var/spool/cron/crontabs/*",
                   "root/.ssh/authorized_keys", "home/*/.ssh/authorized_keys")


def _junk(relative: str) -> bool:
    parts = Path(relative).parts
    return Path(relative).name.startswith("._") or "__pycache__" in parts or Path(relative).name == ".DS_Store"


def _payload(root: Path, relative: str) -> dict:
    base = root / relative
    if not base.is_dir():
        return {}
    return {path.relative_to(root).as_posix(): (path.read_bytes(), os.access(path, os.X_OK))
            for path in base.rglob("*")
            if path.is_file() and not _junk(path.relative_to(root).as_posix())}


def _copy_out(image: str, target: Path) -> str:
    subprocess.run(["docker", "rm", "-fv", CONTAINER], capture_output=True)
    created = subprocess.run(["docker", "create", "--name", CONTAINER, image], capture_output=True, text=True)
    if created.returncode:
        return created.stderr.strip() or "docker create failed"
    try:
        copied = subprocess.run(["docker", "cp", f"{CONTAINER}:/opt/pearnly/deploy-src/.", str(target)],
                                capture_output=True, text=True)
        if copied.returncode:
            return copied.stderr.strip() or "docker cp failed"
    finally:
        subprocess.run(["docker", "rm", "-fv", CONTAINER], capture_output=True)
    return ""


def _signature(root: Path) -> dict:
    return {relative: {path: [hashlib.sha256(content).hexdigest(), executable]
                       for path, (content, executable) in _payload(root, relative).items()} for relative in PAYLOAD}


def _leftovers(wanted: dict, present: dict) -> list:
    """服务器上有、这一版没有的。清单里一整个目录是空的说明清单没读对，不能当成全都多余。"""
    for relative in PAYLOAD:
        if present[relative] and not wanted.get(relative):
            raise SystemExit(f"The release carries nothing under {relative}; refusing to treat the server copy as leftovers")
    return sorted(path for relative in PAYLOAD for path in set(present[relative]) - set(wanted[relative]))


def _referenced(root: Path, paths: list) -> dict:
    """{还被宿主机指着的文件: 指着它的地方}。"""
    host, found = Path(os.environ.get("PEARNLY_HOST_ROOT", "/")), {}
    for pattern in HOST_REFERENCES:
        for name in glob.glob(str(host / pattern)):
            try:
                text = Path(name).read_text(errors="replace")
            except OSError:
                continue
            for path in paths:
                if str(root / path) in text:
                    found.setdefault(path, name)
    return found


def _retire(root: Path, paths: list, keep: Path) -> None:
    if not paths:
        return
    shutil.rmtree(keep, ignore_errors=True)
    keep.mkdir(parents=True, mode=0o700)
    for path in paths:
        target = keep / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(root / path), str(target))
        print(f"moved a file of an earlier release aside: {path} -> {target}")


def _compare(wanted: dict, present: dict) -> list:
    problems = []
    for relative in PAYLOAD:
        for path, (content, executable) in sorted(wanted[relative].items()):
            if path not in present[relative]:
                problems.append(f"missing on the server: {path}")
                continue
            have, have_executable = present[relative][path]
            if have != content:
                problems.append(f"different content: {path}")
            elif have_executable != executable:
                problems.append(f"different executable bit: {path}")
    return problems


def _tools(paths: list) -> list:
    return [path for path in paths if not path.startswith(THEMES)]


def preview(root: Path) -> int:
    """演练：不改任何东西，说同步工具时会发生什么。退出码 1 = 照现在这样部署会停在同步工具。"""
    wanted, present = json.load(sys.stdin), _signature(root)
    leftovers = _leftovers(wanted, present)
    names = {path for files in wanted.values() for path in files}
    have = {path: value for files in present.values() for path, value in files.items()}
    changed = [path for files in wanted.values() for path, value in files.items() if path in have and have[path] != value]
    print(f"update {len(changed)}, add {len(names - set(have))}, leftovers {len(leftovers)}")
    held = _referenced(root, _tools(leftovers))
    for path in leftovers:
        if path in held:
            print(f"BLOCK {path}: {held[path]} still points at it")
        else:
            print(f"will move aside {'when the login service restarts' if path.startswith(THEMES) else 'before the check'}: {path}")
    clash = sorted(path for path in names if (root / path).is_dir()
                   or any((root / parent).is_file() for parent in Path(path).parents))
    for path in clash:
        print(f"BLOCK {path}: a file and a directory of the same name")
    return 1 if held or clash else 0


def main() -> int:
    arguments = sys.argv[1:]
    if len(arguments) == 2 and arguments[0] == "--describe":
        print(json.dumps(_signature(Path(arguments[1]))))
        return 0
    if len(arguments) == 2 and arguments[0] == "--manifest":
        return preview(Path(arguments[1]))
    if len(arguments) != 2 and not (len(arguments) == 4 and arguments[2] in ("--retire", "--retire-themes")):
        print(__doc__, file=sys.stderr)
        return 2
    image, root = arguments[0], Path(arguments[1])
    retire, keep = (arguments[2], Path(arguments[3])) if len(arguments) == 4 else ("", None)
    with tempfile.TemporaryDirectory(prefix="pearnly-deploy-") as folder:
        error = _copy_out(image, Path(folder))
        if error:
            print("Could not read the tooling copy out of the image: " + error, file=sys.stderr)
            return 2
        wanted = {relative: _payload(Path(folder), relative) for relative in PAYLOAD}
        present = {relative: _payload(root, relative) for relative in PAYLOAD}
    if retire:
        leftovers = _leftovers(wanted, present)
        if retire == "--retire-themes":
            _retire(root, [path for path in leftovers if path.startswith(THEMES)], keep / "themes")
            return 0
        held = _referenced(root, _tools(leftovers))
        for path, where in sorted(held.items()):
            print(f"kept {path}: {where} still points at it", file=sys.stderr)
        _retire(root, [path for path in _tools(leftovers) if path not in held], keep / "tools")
        present = {relative: _payload(root, relative) for relative in PAYLOAD}
    problems = _compare(wanted, present)
    for path in sorted(path for relative in PAYLOAD for path in set(present[relative]) - set(wanted[relative])):
        if path.startswith(THEMES):
            print(f"login page file of an earlier release, moved aside when the login service restarts: {path}")
        else:
            problems.append(f"not part of this release: {path}")
    if problems:
        print("The server deploy tooling is not the copy that ships with this image:", file=sys.stderr)
        for line in problems[:20]:
            print("  - " + line, file=sys.stderr)
        print("Sync it from this image first, then activate again:", file=sys.stderr)
        print(f"  docker rm -fv {CONTAINER}; docker create --name {CONTAINER} {image}", file=sys.stderr)
        print(f"  docker cp {CONTAINER}:/opt/pearnly/deploy-src/. {root}/", file=sys.stderr)
        print(f"  docker rm -fv {CONTAINER}", file=sys.stderr)
        return 1
    print("Deploy tooling matches this image")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
