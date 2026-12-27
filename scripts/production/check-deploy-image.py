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
- 部署脚本与定义：同步工具时与各激活脚本开头用 `--retire <目录>` 移走再核对；这一版自己的文件不齐或不同时一个都不移。
  还被宿主机的定时任务、服务、证书续期钩子或 SSH 授权指着的不移，照旧拦下——改名要先改那一处；
  还被正在跑的容器单独挂着的（`mariadb-client.cnf` 一类）先留着、不算不同源：容器这时重启还要它，换成新容器后的下一次核对再移走；
- 登录主题：登录服务重启前，正在跑的旧登录页还在引用旧样式，所以这时只提示、不算不同源；基础层激活在重启它之前
  用 `--retire-themes <目录>` 移走。
移走的放进 <目录>/tools、<目录>/themes，各只留最近一版的（换了一版、又有旧文件时整个换掉），不会越攒越多；
同一版中途失败再跑、或分几次移的，接着放进同一份，前面移走的不丢。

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
# 宿主机上按绝对路径（写在文件里，或本身就是链接）指着部署拷贝里某个文件的地方：指着的文件不能移走
HOST_REFERENCES = ("etc/systemd/system/*", "etc/systemd/system/*.d/*", "usr/local/lib/systemd/system/*",
                   "etc/cron.d/*", "etc/cron.hourly/*", "etc/cron.daily/*", "etc/cron.weekly/*", "etc/cron.monthly/*",
                   "etc/crontab", "var/spool/cron/crontabs/*",
                   "etc/letsencrypt/renewal/*", "etc/letsencrypt/renewal-hooks/*/*", "etc/letsencrypt/cli.ini",
                   "etc/nginx/nginx.conf", "etc/nginx/conf.d/*", "etc/nginx/sites-enabled/*", "etc/nginx/snippets/*",
                   "etc/logrotate.d/*", "etc/sudoers.d/*", "etc/rc.local",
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
        for name in sorted(glob.glob(str(host / pattern))):
            text = os.readlink(name) if os.path.islink(name) else ""
            try:
                text += "\n" + Path(name).read_text(errors="replace")
            except OSError:  # 目录、断了的链接
                pass
            for path in paths:
                if str(root / path) in text:
                    found.setdefault(path, name)
    return found


def _mounted(root: Path, paths: list) -> dict:
    """{正在跑的容器单独挂着的文件: 容器名}。读不到就停，不能当成没有。"""
    if not paths:
        return {}
    try:
        for _attempt in range(5):  # 一次性容器可能在两条命令之间结束，查它就整体失败：重新列一遍再查
            running = subprocess.run(["docker", "ps", "-q"], capture_output=True, text=True)
            names = running.stdout.split()
            shown = subprocess.run(["docker", "inspect", "--format", "{{.Name}}{{range .Mounts}}\t{{.Source}}{{end}}", *names],
                                   capture_output=True, text=True) if names and not running.returncode else running
            if not shown.returncode:
                break
    except OSError as error:
        raise SystemExit(f"Could not read what the running containers mount: {error}")
    if running.returncode or shown.returncode:
        raise SystemExit("Could not read what the running containers mount: " + (running.stderr or shown.stderr).strip())
    if not names:
        return {}
    sources = {}
    for line in shown.stdout.splitlines():
        name, *mounts = line.split("\t")
        for source in mounts:
            sources.setdefault(source, name.lstrip("/"))
    return {path: sources[str(root / path)] for path in paths if str(root / path) in sources}


def _release(wanted: dict) -> str:
    listed = sorted((path, hashlib.sha256(content).hexdigest()) for files in wanted.values() for path, (content, _bit) in files.items())
    return hashlib.sha256(json.dumps(listed).encode()).hexdigest()


def _retire(root: Path, paths: list, keep: Path, release: str) -> None:
    """`<keep>.release` 记着这份留底是哪一版移的：换了一版才清掉重来，同一版接着放。"""
    if not paths:
        return
    owner = keep.with_name(keep.name + ".release")
    if not (owner.is_file() and owner.read_text() == release):
        shutil.rmtree(keep, ignore_errors=True)
        keep.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        owner.write_text(release)
    keep.mkdir(exist_ok=True, mode=0o700)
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
    mounted = _mounted(root, _tools(leftovers))
    for path in leftovers:
        if path in held:
            print(f"BLOCK {path}: {held[path]} still points at it")
        elif path in mounted:
            print(f"will stay until the running container {mounted[path]} is replaced: {path}")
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
    problems = _compare(wanted, present)
    leftovers = _leftovers(wanted, present) if retire or not problems else []
    if retire == "--retire-themes":
        _retire(root, [path for path in leftovers if path.startswith(THEMES)], keep / "themes", _release(wanted))
        return 0
    held, mounted = _referenced(root, _tools(leftovers)), _mounted(root, _tools(leftovers))
    if retire and not problems:
        _retire(root, [path for path in _tools(leftovers) if path not in held and path not in mounted], keep / "tools", _release(wanted))
    left = []
    for path in leftovers:
        if path in held:
            left.append(f"not part of this release: {path} ({held[path]} still points at it)")
        elif path.startswith(THEMES):
            print(f"login page file of an earlier release, moved aside when the login service restarts: {path}")
        elif path in mounted:
            print(f"file of an earlier release, moved aside once the running container {mounted[path]} is replaced: {path}")
        elif (root / path).exists():
            left.append(f"not part of this release: {path}")
    if problems or left:
        print("The server deploy tooling is not the copy that ships with this image:", file=sys.stderr)
        for line in (problems + left)[:20]:
            print("  - " + line, file=sys.stderr)
        if problems:
            print("Sync it from this image first, then activate again:", file=sys.stderr)
            print(f"  docker rm -fv {CONTAINER}; docker create --name {CONTAINER} {image}", file=sys.stderr)
            print(f"  docker cp {CONTAINER}:/opt/pearnly/deploy-src/. {root}/", file=sys.stderr)
            print(f"  docker rm -fv {CONTAINER}", file=sys.stderr)
        elif held:
            print("Point the place named above at the file of this release, then run this again; copying the tooling again does not help",
                  file=sys.stderr)
        else:
            print("docker cp never removes files; move these aside with:", file=sys.stderr)
            print(f"  python3 {root}/scripts/production/check-deploy-image.py {image} {root} --retire {root.parent}/state/retired-tooling", file=sys.stderr)
        return 1
    print("Deploy tooling matches this image")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
