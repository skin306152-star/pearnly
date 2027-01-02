"""分段导出往 zip 里接着写（`exports.stepped`；压缩包与 xlsx 都是 zip，多产品共用）：一段写到一半进程没了，下一段先退回上一段做完时的
样子再接着写，不留半截、不重复。另有取原件时的重试 :func:`patiently`。
"""
import base64
import time

GIVE_UP_SECONDS = 15  # 一次已经等了这么久还取不到就不再试：后面排着写账


def end(pack) -> int:
    """最后一份写完的位置：目录从这里开始。"""
    return pack.start_dir


def remember(path, state, cut) -> dict:
    """记下目录从哪里开始、目录本身：接着写的那一段会盖掉目录，写到一半进程没了就靠它退回这一段做完时的样子。"""
    with open(path, "rb") as handle:
        handle.seek(cut)
        state.update(cut=cut, tail=base64.b64encode(handle.read()).decode("ascii"))
    return state


def rewind(path, state) -> None:
    with open(path, "r+b") as handle:
        handle.truncate(state["cut"])
        handle.seek(state["cut"])
        handle.write(base64.b64decode(state["tail"]))


def patiently(call):
    """一时取不到的再试两次；还不行抛最后那个错。"""
    started = time.monotonic()
    for wait in (1, 3, None):
        try:
            return call()
        except Exception:
            if wait is None or time.monotonic() - started > GIVE_UP_SECONDS:
                raise
            time.sleep(wait)


__all__ = ["end", "patiently", "remember", "rewind"]
