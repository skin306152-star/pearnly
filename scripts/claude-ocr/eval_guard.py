"""评测 / 测试脚本不走生产识别服务（2026-12-15，识别第三车；起因 12-14 回放误经甲骨文 claude-ocr 生产服务真读 549 份、5.19 美元）。

生产服务与评测用的是同一把 Anthropic 密钥（`scripts/claude-ocr/deploy.sh` 配服务时取的就是评测目录那份密钥文件），按密钥的值分不出
「线上」，所以按路拦：环境里带着生产服务的地址、令牌或证书指纹（下面三项，生产 runtime.env 与 `deploy.sh` 写的那几项），就是拿到了线上
那条路——回放（不调模型）一律拿掉、写死占位密钥；真读直接拒绝，要真读就显式给评测密钥直连（`run-gate.sh` 的 GATE_DIRECT_KEY_FILE）。

纯函数：只依赖标准库，``gate.py`` 与本机真读脚本共用。"""
import os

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
