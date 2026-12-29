# -*- coding: utf-8 -*-
"""存档截图：每张单存好后留一张，只存在这台电脑，满 30 天自动删除（主会话 10-26），不进原件层、不上传。

- 每个批次一个目录，目录里有一份清单 ``_batch.json``（批次号、批次开始日期、本批写过的截图文件名）；
- 到期按清单里的日期判断（批次日期满了，再看各张自己记下的日期：旧批次重录时新截的不跟着删），不按文件修改时间（拷贝、杀毒、备份都会改修改时间）；
- 只删清单里列着的、本程序写的文件，目录里别的东西一律不碰，删空了才删目录；没有清单的目录不碰；
- 清理时机：每次批次开始前、结束后各扫一次，CC 启动时也扫一次（``prune``）；不开常驻进程、不定时轮询；
- 结果不明的那张（账套里有没有它还没读清）过了 30 天也留着，有结论后的下一次清理再删；同一批别的照删（主会话 12-24）；
- 删掉后汇报里这张的「回看」显示已过期（``state`` 回 expired），不报错。
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import re
import time
from pathlib import Path
from typing import Callable, Dict, List

from ..logger import get_logger
from . import contract as K

log = get_logger(__name__)

KEEP_DAYS = 30
MANIFEST = "_batch.json"
NEED_HUMAN = "-need-human"  # 转人工那一刻的截图：键是「单据号 + 它」
KEPT, EXPIRED, NONE = "kept", "expired", "none"


def _safe(name: str) -> str:
    return re.sub(r"[^\w.-]", "_", str(name))[:80] or "_"


def _read(folder: Path) -> Dict:
    try:
        data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class Evidence:
    def __init__(self, root: Path, batch_id: str, *, batch_date: str = "", now=time.time):
        """``batch_date``：批次开始日期（ISO，空 = 今天）。"""
        self.root = Path(root)
        self.batch_id = str(batch_id)
        self.dir = self.root / _safe(batch_id)
        self.now = now
        self.batch_date = batch_date or dt.date.fromtimestamp(now()).isoformat()

    def _manifest(self) -> Dict:
        data = _read(self.dir)
        return data or {"batch": self.batch_id, "date": self.batch_date, "files": {}}

    def save(self, doc_id: str, png_b64: str) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        name = f"{_safe(doc_id)}.png"
        (self.dir / name).write_bytes(base64.b64decode(png_b64))
        self._list(str(doc_id), name)
        return self.dir / name

    def _list(self, key: str, name) -> None:
        manifest = self._manifest()
        if name:
            manifest["files"][key] = name
            manifest.setdefault("dates", {})[key] = dt.date.fromtimestamp(self.now()).isoformat()
            manifest.pop("expired", None)   # 清过的旧批次又交来重录：新截的照样满 30 天再清
        else:
            manifest["files"].pop(key, None)
        tmp = self.dir / (MANIFEST + ".tmp")
        tmp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.dir / MANIFEST)

    def append(self, key: str, name: str, text: str) -> None:
        """往这一批目录里的文本文件续写（逐步留证）；头一次登记进清单，随截图到期一起删。"""
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / name
        if not path.is_file():
            self._list(key, name)
        with path.open("a", encoding="utf-8") as out:
            out.write(text)

    def forget(self, key: str) -> None:
        """删掉一张（逐步留证超过上限时的最旧一张）。"""
        self.path(key).unlink(missing_ok=True)
        self._list(key, None)

    def path(self, doc_id: str) -> Path:
        return self.dir / f"{_safe(doc_id)}.png"

    def state(self, doc_id: str) -> str:
        """回看用：kept = 还在；expired = 写过、已到期删掉；none = 这张没有存档截图。"""
        if self.path(doc_id).is_file():
            return KEPT
        return EXPIRED if str(doc_id) in _read(self.dir).get("files", {}) else NONE

    def drop(self) -> None:
        """删批次：连同截图一起真删（只删清单里列着的文件）。"""
        _remove(self.dir, _read(self.dir), keep_manifest=False)


def expired(batch_date: str, now: float) -> bool:
    try:
        day = dt.date.fromisoformat(str(batch_date)[:10])
    except ValueError:
        return False  # 清单里没有可认的日期：判不出，不删
    return (dt.date.fromtimestamp(now) - day).days >= KEEP_DAYS


def _unsure(doc: Dict) -> bool:
    """这张在账套里有没有还说不准：还在录、要再核账套（``recheck``）、账套里留着半截单 / 空单头、留着 Express 等人、
    等补报的（同 ``batch.Runner`` 再交时先读账套的判据）；已存、已作废的有结论。"""
    if doc.get("status") in (K.SAVED, K.VOIDED):
        return False
    return doc.get("status") == K.ENTERING or bool(
        doc.get("recheck") or doc.get("placeholders") or doc.get("partial") or doc.get("held") or doc.get("late_ack"))


def _needed(batches: Path, batch_id: str) -> Callable[[str], bool]:
    """这一批哪些截图过期了还要留（按清单里的键）：结果不明的那张的存档与转人工截图；有这样的单时，不属于哪一张的逐步留证也留。
    批次文件没了（人删了这一批）不留；读不懂的判不出，全留。"""
    try:
        # 换过账套的一批有几份记录（``BatchStore.aside``，D-252）：哪一份里结果不明都算
        files = [batches / f"{batch_id}.json", *sorted(p for p in batches.glob("*.json") if p.name.startswith(f"{batch_id}@"))]
        docs = [doc for path in files if path.exists() or path is files[0] and len(files) == 1
                for doc in json.loads(path.read_text(encoding="utf-8"))["docs"]]
        unsure = {str(doc["doc_id"]) for doc in docs if _unsure(doc)}
        known = {str(doc["doc_id"]) for doc in docs} - unsure
    except FileNotFoundError:
        return lambda _key: False
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return lambda _key: True
    settled = known | {key + NEED_HUMAN for key in known}
    return lambda key: bool(unsure) and key not in settled


def _remove(folder: Path, manifest: Dict, *, keep_manifest: bool, needed: Callable[[str], bool] = lambda _key: False) -> int:
    """删清单里列着的文件，回没删掉的个数（``needed`` 说还要留的也算）。被占用（有人开着看、杀毒在扫）的跳过、别的照删；还有没删掉的就不记「已过期」，下次再来。"""
    left = 0
    for key, name in manifest.get("files", {}).items():
        if needed(str(key)):
            left += 1
            continue
        target = folder / _safe(Path(str(name)).name)
        try:
            target.unlink(missing_ok=True)
        except OSError as error:
            left += 1
            log.info("截图删不掉 %s/%s：%s", folder.name, target.name, type(error).__name__)
    if left:
        return left
    if keep_manifest and manifest:
        # 留下清单（记着已过期），回看时显示「已过期」；目录里只剩清单
        manifest = dict(manifest, expired=True)
        (folder / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    else:
        (folder / MANIFEST).unlink(missing_ok=True)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    return left


def prune(root: Path, *, now=time.time) -> List[str]:
    """扫一遍代录截图目录，删满 30 天的批次截图（结果不明的那张留着，按旁边 ``batches`` 里的批次文件判）。回全部删完的批次号。"""
    root = Path(root)
    done: List[str] = []
    if not root.is_dir():
        return done
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        manifest = _read(folder)
        if not manifest or manifest.get("expired") or not expired(manifest.get("date", ""), now()):
            continue
        try:
            unsure, dates = _needed(root.parent / "batches", str(manifest.get("batch", folder.name))), manifest.get("dates") or {}
            needed = lambda key: unsure(key) or (key in dates and not expired(dates[key], now()))  # noqa: B023, E731
            if not _remove(folder, manifest, keep_manifest=True, needed=needed):
                done.append(str(manifest.get("batch", folder.name)))
        except OSError as error:   # 一批清不了（清单写不进、目录读不了）不挡后面的
            log.info("截图清理跳过 %s：%s", folder.name, type(error).__name__)
    return done

