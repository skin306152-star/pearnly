"""同一份请求只读一次（甲骨文服务侧，2026-12-22 H14，不依赖 Frappe）。

站点等一段读法有上限（``client.SEND_TIMEOUT``），密的长段可能更久。站点等不及断开后，这边那次照样读完、照样付费；站点再来
要同一份时：还在读就接着等它，读完了直接给结果，不再读第二遍。

站点给每次请求一个编号（``request``：站点 + 工作单 + 检查点 + 第几次读），同一编号、同一正文才算同一份；换一次上传就是换一个
编号，不会拿别的上传的结果顶替。没带编号的（旧站点）照旧每次都读。只放内存：服务重启就没有了，站点再来会重新读。
"""
import re
import threading
import time

KEEP_SECONDS = 1800  # 读完的结果留多久：站点几十秒内就会再来，识别排队时限是 30 分钟
KEEP_MOST = 500
ID = re.compile(r"[0-9a-f]{64}")


class _Entry:
    def __init__(self):
        self.ready, self.answer, self.at = threading.Event(), None, None


class Held:
    def __init__(self, clock=time.monotonic):
        self._entries, self._lock, self._clock = {}, threading.Lock(), clock

    def _prune(self):
        done = sorted((entry.at, key) for key, entry in self._entries.items() if entry.at is not None)
        old = self._clock() - KEEP_SECONDS
        extra = len(done) - KEEP_MOST
        for index, (at, key) in enumerate(done):
            if at <= old or index < extra:
                del self._entries[key]

    def run(self, key, work):
        """``work()`` → ``(状态, 正文)``。只留读成了的（200，含模型明说读不出的）；出错的不留，再来就重读。"""
        with self._lock:
            self._prune()
            entry = self._entries.get(key)
            mine = entry is None
            if mine:
                entry = self._entries[key] = _Entry()
        if not mine:
            entry.ready.wait()
            return entry.answer
        try:
            entry.answer = work()
        finally:
            entry.answer = entry.answer or (502, {"error": "interrupted"})
            with self._lock:
                if entry.answer[0] == 200:
                    entry.at = self._clock()
                else:
                    self._entries.pop(key, None)
            entry.ready.set()
        return entry.answer
