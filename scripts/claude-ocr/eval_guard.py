"""评测 / 测试脚本不走生产识别服务（2026-12-15，识别第三车；起因 12-14 回放误经甲骨文 claude-ocr 生产服务真读 549 份、5.19 美元）。

生产服务与评测用的是同一把 Anthropic 密钥（`scripts/claude-ocr/deploy.sh` 配服务时取的就是评测目录那份密钥文件），按密钥的值分不出
「线上」，所以按路拦：环境里带着生产服务的地址、令牌或证书指纹（下面三项，生产 runtime.env 与 `deploy.sh` 写的那几项），就是拿到了线上
那条路——回放（不调模型）一律拿掉、写死占位密钥；真读直接拒绝，要真读就显式给评测密钥直连（`run-gate.sh` 的 GATE_DIRECT_KEY_FILE）。

花费（2026-12-22，起因当天一个窗口评测约 73 美元，把线上共用的余额跑空、线上识别停摆）：余额与线上共用，「测试费不设上限」是说不为省钱缩
样本，不是可以跑空余额。真读一律经 :class:`Meter`：

- 开跑前 :func:`preflight` 先发一次最小请求，不通就不跑。Anthropic 没有给普通密钥查余额的接口，这一步只能确认此刻还能用，看不出还剩多少：
  预计花费超过当日上限的，开跑前先请用户在控制台看余额；
- 单次运行上限（``--cap``）与当日累计上限（``--day-cap``，默认 :data:`DAY_CAP` 美元，所有窗口记同一个文件）：每次调用前都核，到了就停；
- 跑着跑着报余额不足，整轮立刻停，不再逐份试。

只依赖标准库，``gate.py`` 与本机真读脚本共用（本机脚本：``Meter(路径, 上限).wrap(engine._call)`` 换掉 ``engine._call``）。"""
import datetime
import json
import os
import threading
from pathlib import Path

PRODUCTION_ROUTE = ("PEARNLY_CLAUDE_OCR_URL", "PEARNLY_CLAUDE_OCR_TOKEN", "PEARNLY_CLAUDE_OCR_CERT_SHA256")
REPLAY_KEY = "replay-only"


class ProductionRoute(SystemExit):
    """拿到了生产识别服务的那条路：拒绝运行（退出码 2）。"""

    def __init__(self, names):
        super().__init__(2)
        self.names = tuple(names)

    def __str__(self):
        names = ", ".join(self.names)
        return (f"refused: {names} {'is' if len(self.names) == 1 else 'are'} set in this environment -- that is the production "
                "claude-ocr service route, and evaluations and tests never read through it (12-14: a replay read 549 files "
                "through it for 5.19 USD).\n"
                f"  - to replay recorded readings (no model calls): add --replay <dir>; {names} will be dropped for you\n"
                "  - to read for real: unset " + " ".join(self.names) + " and give the evaluation key directly, e.g.\n"
                "      GATE_DIRECT_KEY_FILE=/opt/pearnly-claude-eval/anthropic.key bash scripts/claude-ocr/run-gate.sh invoices --set test --cap 3")


def check(env=None, replay=False):
    """``replay``：不调模型，拿掉生产服务那几项、密钥写成占位值（建得起直连客户端，调不通）。否则带着任一项就抛 :class:`ProductionRoute`。
    返回拿掉的项（回放时）。``env`` 默认 ``os.environ``，原地改。"""
    env = os.environ if env is None else env
    found = [name for name in PRODUCTION_ROUTE if str(env.get(name) or "").strip()]
    if replay:
        for name in PRODUCTION_ROUTE:
            env.pop(name, None)
        env["PEARNLY_ANTHROPIC_API_KEY"] = REPLAY_KEY
        return found
    if found:
        raise ProductionRoute(found)
    return []


DAY_CAP = 20.0
LOW_BALANCE = "credit balance is too low"
BANGKOK = datetime.timezone(datetime.timedelta(hours=7))


class BudgetStop(SystemExit):
    """到了花费上限或余额不足：整轮停下（退出码 3）。不是 ``Exception``，逐份「出错记下、接着下一份」的地方接不住它；停下的那份没有
    存结果，提高上限后同一条命令重跑会接着来。"""

    def __init__(self, why):
        super().__init__(3)
        self.why = why

    def __str__(self):
        return "stopped: " + self.why


def day_file(folder, today=None):
    """当日累计的记账文件（曼谷日期）：每次调用一行 ``{"at", "model", "usd"}``。"""
    today = today or datetime.datetime.now(BANGKOK).date()
    return Path(folder) / f"spend-{today.isoformat()}.jsonl"


class Meter:
    """真读的花费闸：``wrap`` 换掉 ``engine._call``，每次调用前核上限、调用后记账。"""

    def __init__(self, path, run_cap, day_cap=DAY_CAP):
        self.path, self.run_cap, self.day_cap = Path(path), float(run_cap), float(day_cap)
        self.run, self.stopped, self._lock = 0.0, "", threading.Lock()

    def day(self):
        if not self.path.exists():
            return 0.0
        return sum(json.loads(line)["usd"] for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip())

    def before(self):
        with self._lock:
            spent = self.day()  # 每次都读文件：别的窗口同时在跑也算在内
            if not self.stopped and self.run >= self.run_cap:
                self.stopped = f"this run spent {self.run:.2f} USD, its cap is {self.run_cap:.2f} (--cap)"
            if not self.stopped and spent >= self.day_cap:
                self.stopped = (f"today's evaluations spent {spent:.2f} USD, the daily cap is {self.day_cap:.2f} (--day-cap); the balance is "
                                "shared with production -- have the user check it in the Console before raising the cap")
            if self.stopped:
                raise BudgetStop(self.stopped)

    def after(self, model, usd):
        with self._lock:
            self.run += usd
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": datetime.datetime.now(BANGKOK).isoformat(timespec="seconds"), "model": model,
                                     "usd": round(usd, 6)}) + "\n")

    def wrap(self, call):
        def metered(client, model, *args, **kwargs):
            self.before()
            try:
                read, stage = call(client, model, *args, **kwargs)
            except Exception as error:
                if LOW_BALANCE in str(error):
                    self.stopped = "the Anthropic credit balance is used up, and production shares it -- tell the user now"
                    raise BudgetStop(self.stopped) from error
                raise
            self.after(model, stage.get("usd") or 0)
            return read, stage
        return metered


def preflight(client, model):
    """开跑前发一次最小请求：密钥、余额此刻能用才开跑，否则 :class:`BudgetStop`。"""
    try:
        client.messages.create(model=model, max_tokens=16, messages=[{"role": "user", "content": "ok"}])
    except Exception as error:  # noqa: BLE001  哪种不通都不开跑
        raise BudgetStop(f"the minimal request failed, nothing was run: {str(error)[:200]}") from error
