"""生成智能体入口 fatcc.com 的两步登录页（ADR-019），同一份设计出两处，保证两步看起来是同一个页面：

1. 入口站点的第一步（用户名或邮箱 → 继续；多家公司时选一次）：apps/pearnly_control/pearnly_control/www/ai.html
2. Keycloak 的 ai 专用登录主题（密码页、找回密码、设新密码、出错页）：infrastructure/keycloak/themes/pearnly-ai/

小人与 MR.ERP 记账本直接用宣传页 website/scenes.py 生成（不重画），背景点阵与黄色记号笔照搬宣传页。
入口站点在计费服务那套程序上，没有静态文件服务，所以页面的样式、脚本、插图都内联在页面里。

用法：python3 scripts/build-ai-entry.py          生成
      python3 scripts/build-ai-entry.py --check  只检查生成物是否与本脚本一致（CI 用）
"""
import base64
import hashlib
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "website"))
from poster import INK, PAPER  # noqa: E402
from scenes import DEFS, PEN, cc_loaf, mascot  # noqa: E402

PAGE = ROOT / "apps/pearnly_control/pearnly_control/www/ai.html"
THEME = ROOT / "infrastructure/keycloak/themes/pearnly-ai/login"
LINE_URL = "https://line.me/R/ti/p/@pearnly"
FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Thai:wght@400;500;600;700&family=Sriracha&display=swap" rel="stylesheet">')
# 登录页不放猫（用户 2026-10-10 晚：探头的猫、睡觉的猫都删掉）；CC 的形象「吐司胖橘」站在底部那排小人里（scenes.cc_loaf）。
# CC 图标（白字带胡须的原版，frontend/assistant/src/brand/cc-icon.svg）放在登录框里面最上方正中（用户 2026-10-10 晚），顶上只留语言
BRAND_MARK = ('<div class="card-logo">' + (ROOT / "frontend/assistant/src/brand/cc-icon.svg").read_text()
              .replace('width="1024" height="1024"', 'width="56" height="56" role="img" aria-label="CC"').strip() + '<span class="card-name">CC</span></div>')
# 标签页小图标：白字 CC（32 像素带胡须原版，frontend/assistant/public/icon-32.png），直接内嵌
FAVICON = ('<link rel="icon" type="image/png" href="data:image/png;base64,'
           + base64.b64encode((ROOT / "frontend/assistant/public/icon-32.png").read_bytes()).decode() + '">')
MAIL_ICON = ('<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#5f5e5a" stroke-width="1.9" stroke-linecap="round" '
             'stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="m4 7 8 6 8-6"/></svg>')
YOUTUBE_ICON = ('<svg width="17" height="17" viewBox="0 0 24 24" aria-hidden="true"><rect x="2" y="5" width="20" height="14" rx="4.5" fill="#ff0033"/>'
                '<path d="M10 9v6l5.2-3z" fill="#fff"/></svg>')
CONTACTS = ('<div class="contacts">'
            f'<a href="{"https://line.me/R/ti/p/@pearnly"}" target="_blank" rel="noopener">' + "{line}" + '@pearnly</a>'
            '<a href="mailto:hello@pearnly.com">' + "{mail}" + 'hello@pearnly.com</a>'
            '<a href="https://www.youtube.com/@pearnlyth" target="_blank" rel="noopener">' + "{yt}" + 'YouTube</a></div>')
LINE_ICON = ('<svg width="17" height="17" viewBox="0 0 24 24" fill="#06c755" aria-hidden="true"><path d="M12 3C6.5 3 2 6.6 2 11c0 3.9 3.5 7.2 8.3 7.9.3.1.8.2.9.5.1.3.1.7 0 .9l-.1.9c0 .3-.2 1 .9.6 1.1-.5 5.9-3.5 8-6C21.4 14.2 22 12.7 22 11c0-4.4-4.5-8-10-8Z"/></svg>')




CONTACTS = CONTACTS.format(line=LINE_ICON.replace('width="17" height="17"', 'width="16" height="16"'), mail=MAIL_ICON, yt=YOUTUBE_ICON)

# ---------------- 插图：宣传页的小人 + 对话泡点缀（每个泡对得上它主人的身份） ----------------

def bubble(x, y, w, h, inner, cls=""):
    return (f'<g transform="translate({x} {y})"><g class="deco bubble {cls}">'
            f'<rect x="0" y="0" width="{w}" height="{h}" rx="16" fill="{PAPER}"/>'
            f'<path d="M14 {h - 1} l4 14 l10 -14" fill="{PAPER}"/>{inner}</g></g>')


def sparkle(x, y, s=1.0, cls=""):
    return (f'<g transform="translate({x} {y}) scale({s})"><g class="deco sparkle {cls}">'
            '<path d="M0 -12 Q2 -2 12 0 Q2 2 0 12 Q-2 2 -12 0 Q-2 -2 0 -12 Z" fill="#ffd84d" stroke-width="2.2"/></g></g>')


def receipt(x, y, rot, cls=""):
    zig = " l-4 6 l-4 -6" * 4
    return (f'<g transform="translate({x} {y}) rotate({rot})"><g class="deco drift {cls}">'
            f'<path d="M0 0 H32 V40{zig} Z" fill="{PAPER}" stroke-width="2.4"/>'
            '<path d="M7 10 H25 M7 18 H21 M7 26 H17" stroke="#bdb7aa" stroke-width="2.4"/></g></g>')


def plane(x, y, cls=""):
    return (f'<g transform="translate({x} {y})"><g class="deco plane {cls}">'
            f'<path d="M0 12 L44 0 L20 28 Z" fill="{PAPER}" stroke-width="2.4"/><path d="M44 0 L14 17 L20 28" stroke-width="2.2"/>'
            '<path d="M-6 22 q-20 6 -40 -2 q-16 -6 -30 2" stroke="#bdb7aa" stroke-width="2.2" stroke-dasharray="2 7"/></g></g>')


DOTS = "".join(f'<circle class="dot d{i}" cx="{22 + i * 16}" cy="20" r="4" fill="{INK}" stroke="none"/>' for i in range(3))
TICK = '<path d="M18 21 l8 8 l16 -18" stroke="#2e8a55" stroke-width="3.6"/>'
CHART = ('<path d="M16 32 V18 M28 32 V10 M40 32 V22 M52 32 V14" stroke="#5b86d6" stroke-width="5"/>'
         '<path d="M12 34 H58" stroke-width="2"/>')
MONEY = f'<text x="46" y="27" font-size="15" font-family="Sriracha, cursive" text-anchor="middle" fill="{INK}" stroke="none">฿540.00</text>'
PHOTO = ('<rect x="16" y="9" width="34" height="25" rx="4" fill="#eaf3fb" stroke-width="2.4"/>'
         '<path d="M18 31 l10 -10 l7 7 l5 -5 l8 8" stroke="#5b86d6" stroke-width="2.4"/>'
         '<circle cx="41" cy="16" r="3" fill="#ffd84d" stroke-width="1.8"/>')


def scene(cls, view, ground, parts):
    return (f'<svg class="scene-svg {cls}" viewBox="{view}" preserveAspectRatio="xMidYMax meet" aria-hidden="true" focusable="false">'
            f'<g filter="url(#hd-pencil)" {PEN}><path d="{ground}" stroke="#c7cfdb" stroke-width="3" stroke-dasharray="10 9"/>'
            + "".join(parts) + '</g></svg>')


def stand(x, ground, k, prop, kind, lift=8):
    """小人站在虚线上方一点点（脚底离线 lift），不踩线；脚底在髋部下方 41 个单位。"""
    return mascot(x, ground - lift - 41 * k, k, "", prop, kind)


# 底部一排：宣传页的小人加上 CC 的吐司胖橘，从左到右由矮到高（用户 2026-10-10 晚）：DMS、ERP、Cowork、胖橘、MR.ERP；
# 气泡跟着各自的小人走（胖橘自己举着打勾的泡泡，这排不再另放打勾泡泡）。
SCENE_WIDE = scene("wide", "0 0 1200 300", "M40 286 H1160", [
    bubble(163, 118, 66, 44, PHOTO, "b2"), bubble(370, 66, 92, 42, MONEY, "b3"),
    bubble(581, 92, 76, 40, DOTS, "typing"), bubble(1079, 28, 70, 44, CHART, "b4"),
    sparkle(76, 120, 0.9, "s1"), sparkle(460, 74, 0.7, "s2"), sparkle(690, 128, 0.9, "s3"),
    receipt(300, 204, -14, "r1"), plane(960, 30, "p1"),
    stand(140, 286, 0.95, "camera", "dms"), stand(350, 286, 0.95, "basket", "erp"),
    stand(555, 286, 0.95, "pencil", "cowork"), cc_loaf(790, 286, 0.6), stand(1030, 286, 1.55, "stamp", "mrerp")])
SCENE_PHONE = scene("phone", "0 0 620 330", "M10 316 H610", [
    bubble(76, 170, 66, 44, PHOTO, "b2"), bubble(180, 120, 92, 42, MONEY, "b3"), bubble(300, 150, 70, 38, DOTS, "typing"),
    bubble(540, 30, 70, 44, CHART, "b4"), sparkle(22, 150, 0.8, "s1"), sparkle(262, 96, 0.7, "s2"), sparkle(604, 120, 0.7, "s4"),
    plane(440, 50, "p1"),
    stand(58, 316, 0.74, "camera", "dms", 7), stand(172, 316, 0.74, "basket", "erp", 7),
    stand(286, 316, 0.74, "pencil", "cowork", 7), cc_loaf(404, 316, 0.46, 7), stand(528, 316, 1.04, "stamp", "mrerp", 7)])

# ---------------- 样式：宣传页的底色、点阵、记号笔与按钮；也给 Keycloak 流程页的表单类名上样式 ----------------

CSS = """
:root{--bg:#f8f8f6;--ink:#141413;--text:#1f1e1b;--muted:#5f5e5a;--faint:#8f8d87;--line:#e7e5df;--line-strong:#d6d3ca;--soft:#f2f1ed;--ease:cubic-bezier(.2,.7,.2,1);
--sans:"IBM Plex Sans Thai",-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--text);font:16px/1.6 var(--sans);-webkit-font-smoothing:antialiased}
:lang(zh) body,:lang(zh-CN) body{font-family:"PingFang SC","Noto Sans SC","Microsoft YaHei",var(--sans)}
canvas.dots{position:fixed;inset:0;z-index:0;pointer-events:none}
.hd-defs{position:absolute}
.page{position:relative;z-index:1;height:100dvh;display:flex;flex-direction:column;align-items:center;overflow-x:clip}
.top{position:absolute;top:0;right:0;display:flex;align-items:center;justify-content:flex-end;padding:18px 24px}
.langs{display:flex;gap:2px;padding:3px;border:1px solid var(--line);border-radius:999px;background:rgba(255,255,255,.7)}
.langs a{font-size:13px;color:var(--muted);padding:3px 11px;border-radius:999px;text-decoration:none}
.langs a.on{background:var(--ink);color:#fff}
.hero{width:100%;max-width:560px;padding:clamp(56px,9vh,84px) 16px 0;text-align:center}
.card{position:relative;width:100%;max-width:392px;margin:0 auto;background:#fff;border:1px solid var(--line);border-radius:20px;padding:24px;text-align:left;
box-shadow:0 1px 2px rgba(20,20,19,.04),0 16px 40px -12px rgba(20,20,19,.14),0 48px 96px -32px rgba(20,20,19,.12)}
.card h2{margin:0 0 14px;font-size:17px;font-weight:600;color:var(--ink);text-align:center}
.input,.field input{display:block;width:100%;height:44px;border:1px solid var(--line-strong);border-radius:12px;padding:0 14px;font:inherit;font-size:15px;color:var(--ink);background:#fff;outline:none;transition:border-color .15s,box-shadow .15s}
.input::placeholder,.field input::placeholder{color:var(--faint)}
.input:focus,.field input:focus{border-color:var(--ink);box-shadow:0 0 0 3px rgba(20,20,19,.07)}
.btn,.primary-btn{display:flex;align-items:center;justify-content:center;gap:8px;width:100%;height:42px;margin-top:12px;border:0;border-radius:999px;background:var(--ink);color:#fff;font:inherit;font-size:15px;font-weight:500;cursor:pointer;text-decoration:none;
box-shadow:0 1px 2px rgba(20,20,19,.2),inset 0 1px 0 rgba(255,255,255,.08);transition:transform .2s var(--ease),background .2s}
.btn:hover,.primary-btn:hover{background:#2a2925;transform:translateY(-1px)}
.btn[disabled]{opacity:.6;cursor:default;transform:none}
.btn.light{background:#fff;color:var(--ink);border:1px solid var(--line);box-shadow:0 1px 2px rgba(20,20,19,.06);margin-top:0}
.btn.light:hover{background:#fff;border-color:var(--line-strong)}
.contacts{display:flex;flex-wrap:wrap;justify-content:center;gap:6px 16px;margin-top:20px}
.contacts a{display:inline-flex;align-items:center;gap:6px;color:var(--ink);font-size:13px;text-decoration:none;padding:2px 0;border-bottom:1px solid transparent}
.contacts a:hover{border-bottom-color:var(--line-strong)}
.hm-spark{transform-box:fill-box;transform-origin:center}
.hm-spark{animation:twinkle 2.2s ease-in-out}
.hm-laugh{opacity:0}.hm-ai .hm-calm,.hm-ai .hm-laugh,.hm-cc .hm-calm,.hm-cc .hm-laugh{animation:tomo-calm 8s}.hm-ai .hm-laugh,.hm-cc .hm-laugh{animation-name:tomo-laugh}
.hm-cc .hm-calm,.hm-cc .hm-laugh{animation-delay:-3s}
@keyframes tomo-calm{0%,72%,92%,100%{opacity:1}75%,89%{opacity:0}}@keyframes tomo-laugh{0%,72%,92%,100%{opacity:0}75%,89%{opacity:1}}
.hm-ai:hover .hm-calm,.hm-cc:hover .hm-calm,.hm.hm-laughing .hm-calm{animation:none;opacity:0}.hm-ai:hover .hm-laugh,.hm-cc:hover .hm-laugh,.hm.hm-laughing .hm-laugh{animation:none;opacity:1}
.cc-tail{animation:cc-tail 2.6s ease-in-out}@keyframes cc-tail{50%{transform:rotate(-14deg)}}
.cc-bell{animation:cc-bell 2.2s ease-in-out}@keyframes cc-bell{25%{transform:rotate(12deg)}75%{transform:rotate(-12deg)}}
.cc-hold{animation:cc-hold 5s ease-in-out}@keyframes cc-hold{50%{transform:rotate(-5deg)}}
.cc-tick{stroke-dasharray:1;animation:cc-tick 5s ease-out}@keyframes cc-tick{0%{stroke-dashoffset:1}18%,100%{stroke-dashoffset:0}}
.or{display:flex;align-items:center;gap:12px;margin:18px 0 14px;color:var(--faint);font-size:12.5px}
.or::before,.or::after{content:"";flex:1;height:1px;background:var(--line)}
.who{display:flex;align-items:center;justify-content:space-between;gap:8px;height:44px;padding:0 6px 0 14px;border-radius:12px;background:var(--soft);margin-bottom:10px;font-size:15px;color:var(--ink)}
.who span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.who button,.link-btn{border:0;background:none;color:var(--muted);font:inherit;font-size:13px;padding:4px 8px;border-radius:999px;cursor:pointer;text-decoration:none}
.who button:hover,.link-btn:hover{background:#e8e6df;color:var(--ink)}
.forgot{display:block;margin-top:12px;text-align:center}
.legal{margin:16px 0 0;text-align:center;color:var(--faint);font-size:12px;line-height:1.6}
.legal a{color:var(--muted);text-decoration:underline;text-underline-offset:3px;text-decoration-color:var(--line-strong);white-space:nowrap}
.err,.pn-field-error{display:block;margin:6px 2px 0;color:#c4373a;font-size:12.5px}
.err[hidden]{display:none}
.notice,.auth-message:not(:empty){margin:0 0 12px;padding:9px 12px;border-radius:10px;background:var(--soft);color:var(--text);font-size:13.5px}
.auth-message.error{background:#fdecec;color:#a52d2f}.auth-message.success{background:#e8f5ec;color:#1d6b3c}
.picks{display:grid;gap:8px}
.pick{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;color:var(--ink);text-decoration:none;transition:border-color .15s,background .15s}
.pick:hover{border-color:var(--line-strong);background:#fbfbf9}
.pick b{font-weight:500}.pick small{color:var(--faint);font-size:12.5px}
.form-stack{display:grid;gap:12px}.form-row label{display:block;margin:0 0 6px;font-size:13px;color:var(--muted)}
.card-logo{display:flex;align-items:center;justify-content:center;gap:12px;margin:2px 0 20px}.card-logo svg{display:block}
.card-name{font-family:"Helvetica Neue",Arial,sans-serif;font-weight:800;font-size:40px;line-height:1;letter-spacing:.02em;color:#F28C28}
.field{position:relative}.field-icon{display:none}
/* 入口页带着密码跳来、马上自动提交的那一下（.pn-auto）：看起来还是入口页点完登录的样子，不闪、不变色（用户 12-24）。
   不淡入，账号照入口页的白底输入框，密码框不亮边框、不出光标，按钮与入口页点过之后同样灰。停下来（要人改账号密码）时脚本会去掉 .pn-auto，恢复正常样子。 */
.pn-auto .step{animation:none}.pn-auto .who{background:#fff;border:1px solid var(--line-strong);padding:0 14px}.pn-auto .who button{display:none}
.pn-auto #kc-login,.pn-auto .remember{pointer-events:none}.pn-auto #kc-login{opacity:.6}
.pn-auto .field input:focus{border-color:var(--line-strong);box-shadow:none;caret-color:transparent}
.pn-auto .remember .link-btn{display:inline-block}
.toggle-password{position:absolute;right:8px;top:50%;transform:translateY(-50%);border:0;background:none;color:var(--faint);padding:4px;cursor:pointer;width:30px;height:30px}
.toggle-password svg{width:18px;height:18px}
.form-split{display:flex;align-items:center;justify-content:space-between;font-size:13px}
.checkline{display:flex;align-items:center;gap:6px;color:var(--muted);cursor:pointer}.checkline input{width:15px;height:15px;margin:0;accent-color:var(--ink)}
.form-split.remember{margin:10px 2px 0}.form-split.remember .forgot{display:inline;margin:0}.form-split.remember .link-btn{padding:4px 0}
.pn-info{margin-top:14px;text-align:center;font-size:13px;color:var(--muted)}
/* 页面正好一屏（CC 桌面窗口 1280×650 时也不出滚动条）：登录框按内容高，底部那排小人占剩下的高度、等比缩放；太矮就不放小人。 */
.scene{width:100%;max-width:1200px;flex:1 1 0;min-height:0;display:flex;align-items:flex-end;padding:16px 8px 0}
.scene-svg{display:block;width:100%;height:100%;overflow:visible}.scene-svg.phone{display:none}
.hm-hop,.hm-eyes,.deco,.dot{transform-box:fill-box;transform-origin:center}
.hm-arm,.hm-wave,.hm-leg{transition:transform .35s var(--ease)}
.hm .hm-eyes{animation:blink 5s}
@keyframes blink{0%,95%,100%{transform:none}97%{transform:scaleY(.1)}}
.hm.hm-hopping .hm-hop{animation:hop .6s var(--ease)}
@keyframes hop{35%{transform:translateY(-22px)}60%{transform:translateY(0) scaleY(.94)}}
.hm.hm-cheer .hm-wave{animation:cheer 1s var(--ease) 2}
@keyframes cheer{30%,70%{transform:rotate(130deg)}50%{transform:rotate(105deg)}}
.hm-mouth{transform-box:fill-box;transform-origin:center top;transition:transform .3s var(--ease)}
.hm.hm-cheer .hm-mouth{transform:scale(1.3,1.5)}
.hm-flash{opacity:0}.hm.hm-snap .hm-flash{animation:flash .5s .2s ease-out both}@keyframes flash{0%{opacity:.95}100%{opacity:0}}
.hm-laser{opacity:.35;transition:opacity .15s}.hm.hm-beep .hm-laser{opacity:1}
.shy .hm .hm-eyes{animation:none;transform:scaleY(.1)}.shy .hm .hm-mouth{transform:scale(.7,.6)}
.bubble{animation:float 5s ease-in-out}.b2{animation-delay:-1.2s}.b3{animation-delay:-2.4s}.b4{animation-delay:-3.6s}
@keyframes float{50%{transform:translateY(-7px)}}
.dot{animation:typing 1.2s}.d1{animation-delay:.15s}.d2{animation-delay:.3s}
@keyframes typing{0%,60%,100%{transform:translateY(0);opacity:.35}30%{transform:translateY(-5px);opacity:1}}
.sparkle{animation:twinkle 2.6s ease-in-out}.s2{animation-delay:-.7s}.s3{animation-delay:-1.4s}.s4{animation-delay:-2s}
@keyframes twinkle{50%{transform:scale(.55) rotate(25deg);opacity:.5}}
.drift{animation:drift 7s ease-in-out}.r2{animation-delay:-3s}
@keyframes drift{50%{transform:translate(6px,-10px) rotate(8deg)}}
.plane{animation:glide 9s ease-in-out}
@keyframes glide{0%,100%{transform:translate(0,0)}50%{transform:translate(18px,-12px)}}
.step{animation:in .35s var(--ease)}@keyframes in{from{opacity:0;transform:translateY(6px)}}
@media (max-width:640px){.card{padding:20px;border-radius:18px}.top{position:static;align-self:stretch;padding:14px 16px}.hero{padding-top:clamp(16px,4vh,48px)}.scene{padding-top:24px}.scene-svg.wide{display:none}.scene-svg.phone{display:block}}
@media (min-width:641px) and (max-height:600px){.scene{display:none}}
@media (prefers-reduced-motion:reduce){*{animation:none!important}}
""".strip()

# 背景点阵（宣传页 site.js dots() 原样）+ 小人：眼睛跟鼠标、随机做自己的动作、点一下跳、输密码时闭眼。
# 点阵任何时候最多一条绘制循环（raf 记着排着的那一帧）：页面看不见时取消、停画，变回看得见时没有排着的才另起；改窗口大小只重画一次，
# 不另起循环（10-18：原来每次从看不见变回看得见、每次改窗口大小都多一条循环，越开越费；样子不变）。
# 动的都只走一轮（用户 10-18 晚：「登录页的小猫和装饰动画改为就循环一次」，录制机实测开着登录页约 1.2 个核）：点阵波浪走一个周期
# （sin(t·0.7)，约 9 秒，周期末与开头同一画面）就停画，之后只在鼠标移动、点阵跟着鼠标还没跟完时画；小人随机动作每个轮一次就停；
# 样式里的形象与装饰动画（见 CSS）只播一次。点一下跳、悬停笑、眼睛跟鼠标、输密码闭眼照旧。
JS = """
(function(){var reduce=matchMedia('(prefers-reduced-motion: reduce)').matches;
var canvas=document.querySelector('canvas.dots');if(canvas&&canvas.getContext){var ctx=canvas.getContext('2d'),GAP=22,R=1,REACH=150,w=0,h=0,dpr=1,mouse={x:-9999,y:-9999,tx:-9999,ty:-9999},t0=performance.now(),END=2*Math.PI/.7*1000,drawn=0;
function size(){dpr=Math.min(window.devicePixelRatio||1,2);w=innerWidth;h=innerHeight;canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);canvas.style.width=w+'px';canvas.style.height=h+'px';ctx.setTransform(dpr,0,0,dpr,0,0);ctx.fillStyle='#141413'}
function draw(now){drawn=Math.min(now-t0,END);var t=drawn/1000;mouse.x+=(mouse.tx-mouse.x)*.12;mouse.y+=(mouse.ty-mouse.y)*.12;ctx.clearRect(0,0,w,h);
for(var y=0;y<h+GAP;y+=GAP){for(var x=GAP/2;x<w;x+=GAP){var wave=reduce?0:.5+.5*Math.sin(t*.7-(x+y)*.008),a=.10+wave*.06,r=R,px=x,py=y,dx=x-mouse.x,dy=y-mouse.y,d=Math.sqrt(dx*dx+dy*dy);
if(d<REACH){var k=1-d/REACH;k=k*k;a+=k*.45;r+=k*1.3;if(d>.1){px+=dx/d*k*7;py+=dy/d*k*7}}ctx.globalAlpha=a;ctx.beginPath();ctx.arc(px,py,r,0,6.2832);ctx.fill()}}
}
var raf=0;function frame(now){raf=0;draw(now);loop()}
function moving(){return drawn<END||Math.abs(mouse.tx-mouse.x)+Math.abs(mouse.ty-mouse.y)>.5}
function loop(){if(!reduce&&!document.hidden&&!raf&&moving())raf=requestAnimationFrame(frame)}
size();draw(performance.now());loop();addEventListener('resize',function(){size();draw(performance.now())});
if(!reduce){addEventListener('pointermove',function(e){mouse.tx=e.clientX;mouse.ty=e.clientY;loop()},{passive:true});document.addEventListener('pointerleave',function(){mouse.tx=mouse.ty=-9999;loop()});
document.addEventListener('visibilitychange',function(){if(!document.hidden)loop();else if(raf){cancelAnimationFrame(raf);raf=0}})}}
var scene=document.querySelector('.scene'),all=[].slice.call(document.querySelectorAll('.hm'));
function play(m,cls,ms){m.classList.remove(cls);void m.getBoundingClientRect();m.classList.add(cls);setTimeout(function(){m.classList.remove(cls)},ms||1200)}
function act(m){var k=m.getAttribute('class');if(k.indexOf('hm-ai')>=0||k.indexOf('hm-cc')>=0)return 'hm-laughing';if(k.indexOf('hm-dms')>=0)return 'hm-snap';if(k.indexOf('hm-erp')>=0)return 'hm-beep';return Math.random()<.5?'hm-hopping':'hm-cheer'}
window.pearnlyCheer=function(){all.forEach(function(m,i){setTimeout(function(){play(m,'hm-cheer',2000);play(m,'hm-laughing',2000)},i*120)})};
if(!reduce){var round=all.slice().sort(function(){return Math.random()-.5}),turns=setInterval(function(){var m=round.shift();if(!round.length)clearInterval(turns);if(m&&m.getBoundingClientRect().width)play(m,act(m),1400)},2600)}
all.forEach(function(m){m.style.cursor='pointer';m.addEventListener('click',function(){play(m,'hm-hopping',700);play(m,'hm-laughing',1400)})});
document.addEventListener('focusin',function(e){if(e.target.type==='password')document.body.classList.add('shy')});
document.addEventListener('focusout',function(e){if(e.target.type==='password')document.body.classList.remove('shy')});
var looks=[].slice.call(document.querySelectorAll('.hm .m-look')),px=0,py=0,q=false;
function upd(){q=false;if(document.body.classList.contains('shy'))return;looks.forEach(function(g){var r=g.closest('.hm').getBoundingClientRect();if(!r.width)return;
var dx=px-(r.left+r.width/2),dy=py-(r.top+r.height*.3),d=Math.sqrt(dx*dx+dy*dy)||1,k=Math.min(1,d/240)*(g.closest('.hm-mrerp')?3:g.closest('.hm-cc')?7:5);g.setAttribute('transform','translate('+(dx/d*k).toFixed(2)+' '+(dy/d*k).toFixed(2)+')')})}
if(!reduce)addEventListener('pointermove',function(e){px=e.clientX;py=e.clientY;if(!q){q=true;requestAnimationFrame(upd)}},{passive:true});
})();
""".strip()

GENERATED = "生成文件：改设计请改 scripts/build-ai-entry.py 后重新生成，不要直接改这里。"

# ---------------- 1. 入口站点第一步（Frappe www 页面，Jinja） ----------------

PAGE_HTML = """<!doctype html>
<!-- """ + GENERATED + """ -->
<html lang="{{ lang }}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CC</title>""" + FAVICON + """<meta name="robots" content="noindex">""" + FONTS + """
<style>""" + CSS + """</style></head>
<body>
<canvas class="dots" aria-hidden="true"></canvas>""" + DEFS + """
<div class="page">
  <header class="top">
    <nav class="langs" aria-label="{{ _("Language") }}">{% for code, label in langs %}<a href="#" data-lang="{{ code }}"{% if code == lang %} class="on"{% endif %}>{{ label }}</a>{% endfor %}</nav>
  </header>
  <section class="hero">
    {% if mode == "pick" %}
    <div class="card step">""" + BRAND_MARK + """
      <h2>{{ _("Choose a workspace") }}</h2>
      <div class="picks">{% for s in sites %}<a class="pick" href="/api/method/pearnly_control.assistant_entry.api.choose?pick={{ pick | urlencode }}&amp;site={{ s.site | urlencode }}"><b>{{ s.company | e }}</b><small>{{ products.get(s.product, s.product) }}</small></a>{% endfor %}</div>
    </div>
    {% elif mode == "none" %}
    <div class="card step">""" + BRAND_MARK + """
      <p class="notice">{{ _("This account has no workspace available. Contact your administrator.") }}</p>
      <a class="btn" href="/?fresh=1">{{ _("Back") }}</a>
    </div>
    {% else %}
    {% if switch %}
    <div class="card step" id="switch">""" + BRAND_MARK + """
      <h2>{{ _("Choose a workspace") }}</h2>
      <div class="picks">{% for r in switch %}<a class="pick" {% if r.site %}href="https://{{ r.site }}/assistant"{% else %}href="#" data-login="{{ r.login | e }}" data-product="{{ r.product | e }}"{% endif %}><b>{{ products[r.product] }}</b><small>{{ (r.site or r.login) | e }}</small></a>{% endfor %}</div>
      <p style="margin:12px 0 0;text-align:center"><a class="link-btn" href="/?fresh=1">{{ _("Log in") }}</a></p>
    </div>
    {% endif %}
    <div class="card step" id="which" hidden>""" + BRAND_MARK + """
      <h2>{{ _("Choose a workspace") }}</h2>
      <div class="picks" id="which-picks"></div>
      <p style="margin:12px 0 0;text-align:center"><a class="link-btn" href="#" id="which-back">{{ _("Back") }}</a></p>
    </div>
    <form class="card" id="entry" novalidate{% if switch %} hidden{% endif %}>""" + BRAND_MARK + """
      <input class="input" id="login" name="login" autocomplete="username" autocapitalize="none" spellcheck="false" placeholder="{{ _("Username or email") }}" autofocus>
      <div class="field" style="margin-top:10px">
        <input id="password" name="password" type="password" autocomplete="current-password" placeholder="{{ _("Password") }}">
        <button class="toggle-password" type="button" data-toggle-password="password" aria-label="{{ _("Show or hide password") }}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6Z"/><circle cx="12" cy="12" r="3"/></svg></button>
      </div>
      <div class="form-split remember">
        <label class="checkline"><input type="checkbox" id="remember"> {{ _("Remember me") }}</label>
        <a class="link-btn" href="#" id="forgot">{{ _("Forgot password ?") }}</a>
      </div>
      <span class="err" id="err" role="alert" hidden></span>
      <button class="btn" type="submit" id="go">{{ _("Log in") }}</button>
      """ + CONTACTS + """
      <p class="legal">{{ legal_html | safe }}</p>
    </form>
    {% endif %}
  </section>
  <div class="scene">""" + SCENE_WIDE + SCENE_PHONE + """</div>
</div>
<script>""" + JS + """
(function(){
  document.querySelectorAll('[data-lang]').forEach(function(a){a.addEventListener('click',function(e){e.preventDefault();
    document.cookie='pearnly_locale='+a.getAttribute('data-lang')+'; path=/; max-age=31536000; samesite=lax; secure';
    // 点过语言才带这个（30 分钟）：这次登录算用户在这台设备上自己选的语言（entry.go 带 picked=1）
    document.cookie='pearnly_locale_picked=1; path=/; max-age=1800; samesite=lax; secure';location.reload()})});
  // 账号密码在同一个框里填（用户 2026-10-10 晚）。密码校验在账号所在账号池的登录服务（另一个域名）上：
  // 这里只问出该去哪个登录服务，密码放在跳转地址的 # 后面带过去（# 后面的内容浏览器不发给任何服务器），
  // 那边的登录页读出来、马上从地址栏抹掉、自动提交（THEME_JS）。「忘记密码」同样先找到账号池，再直接打开那边的找回密码页。
  if(/^#pn/.test(location.hash))history.replaceState(null,'',location.pathname+location.search);
  document.querySelectorAll('[data-toggle-password]').forEach(function(b){b.addEventListener('click',function(){
    var i=document.getElementById(b.getAttribute('data-toggle-password'));if(i)i.type=i.type==='password'?'text':'password'})});
  var form=document.getElementById('entry');if(!form)return;
  // 从哪家公司的站点来的（?site=）：两个产品有同名的人时按那家登
  var site=new URLSearchParams(location.search).get('site')||'';
  var input=document.getElementById('login'),pw=document.getElementById('password'),err=document.getElementById('err'),go=document.getElementById('go');
  var remember=document.getElementById('remember');remember.checked=true;try{remember.checked=localStorage.getItem('pn-remember')!=='0'}catch(e){}
  var sw=document.getElementById('switch');
  function fail(text){if(sw)sw.hidden=true;form.hidden=false;err.textContent=text;err.hidden=false;go.disabled=false}
  input.addEventListener('input',function(){err.hidden=true});pw.addEventListener('input',function(){err.hidden=true});
  // 两个产品都有这个账号、这台设备又没登过：点一下是哪个产品的，再接着登；密码一直留在这一页里
  var names={{ products | tojson }},which=document.getElementById('which'),picks=document.getElementById('which-picks');
  function choose(choices,tail){picks.textContent='';choices.forEach(function(products){
      var a=document.createElement('a'),b=document.createElement('b');a.className='pick';a.href='#';
      b.textContent=products.map(function(p){return names[p]||p}).join(' / ');a.appendChild(b);
      a.addEventListener('click',function(e){e.preventDefault();which.hidden=true;form.hidden=false;start(tail,products[0])});picks.appendChild(a)});
    form.hidden=true;which.hidden=false;picks.firstChild.focus()}
  document.getElementById('which-back').addEventListener('click',function(e){e.preventDefault();which.hidden=true;form.hidden=false;input.focus()});
  // 「切换账号」里还没登过的那个产品：账号带过去，到登录页输密码
  document.querySelectorAll('#switch [data-login]').forEach(function(a){a.addEventListener('click',function(e){e.preventDefault();
    input.value=a.getAttribute('data-login');start(function(){return ''},a.getAttribute('data-product'))})});
  function start(tail,product){var v=input.value.trim();
    if(!v){input.focus();return fail({{ _("Enter your username or email.") | tojson }})}
    go.disabled=true;if(window.pearnlyCheer)window.pearnlyCheer();
    fetch('/api/method/pearnly_control.assistant_entry.api.start',{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':'application/json','X-Frappe-CSRF-Token':{{ csrf_token | tojson }}},body:JSON.stringify({login:v,site:site,product:product||''})})
    .then(function(r){return r.json().then(function(b){return {ok:r.ok,b:b}})})
    .then(function(x){if(x.ok&&x.b.message&&x.b.message.url){location.href=x.b.message.url+tail();return}
      if(x.ok&&x.b.message&&x.b.message.choices){go.disabled=false;return choose(x.b.message.choices,tail)}
      fail({{ _("The sign-in service is not available. Try again later.") | tojson }})})
    .catch(function(){fail({{ _("The sign-in service is not available. Try again later.") | tojson }})})}
  form.addEventListener('submit',function(e){e.preventDefault();
    if(input.value.trim()&&!pw.value){pw.focus();return fail({{ _("Enter your password.") | tojson }})}
    try{localStorage.setItem('pn-remember',remember.checked?'1':'0')}catch(e){}
    start(function(){return '#pn='+encodeURIComponent(pw.value)+(remember.checked?'&rm=1':'')})});
  document.getElementById('forgot').addEventListener('click',function(e){e.preventDefault();start(function(){return '#pn-forgot'})});
})();
</script>
</body></html>
"""

# ---------------- 2. Keycloak ai 专用主题（第二步：密码；以及找回 / 设新密码 / 出错页） ----------------

THEME_JS = JS + """
(function(){
  // 入口第一页带过来的密码 / 找回密码（# 后面，见入口页脚本）：先从地址栏抹掉，再自动提交或打开找回密码页。
  // 登录页出错（密码不对等）时不自动提交，照常显示出错的登录框。
  var h=location.hash;
  if(/^#pn/.test(h)){history.replaceState(null,'',location.pathname+location.search);
    var f=document.getElementById('kc-form-login'),p=document.getElementById('password'),u=document.getElementById('username'),a=document.querySelector('.forgot a');
    if(h==='#pn-forgot'&&a){location.replace(a.href);return}
    if(h.indexOf('#pn=')===0&&f&&p&&u&&u.value&&!document.querySelector('.pn-field-error,.auth-message.error')){
      var parts=h.slice(4).split('&'),rm=document.getElementById('rememberMe');
      try{p.value=decodeURIComponent(parts[0])}catch(e){p.value=''}
      if(rm)rm.checked=parts.indexOf('rm=1')>0;
      if(p.value){f.submit();return}}
    document.documentElement.classList.remove('pn-auto')}
  var change=document.getElementById('who-change');
  if(change)change.addEventListener('click',function(){var who=document.getElementById('who'),u=document.getElementById('username');
    var input=document.createElement('input');input.className='input';input.id='username';input.name='username';input.type='text';input.autocomplete='username';
    input.style.marginBottom='10px';input.value='';u.remove();who.replaceWith(input);input.focus()});
  document.querySelectorAll('[data-toggle-password]').forEach(function(b){b.addEventListener('click',function(){
    var i=document.getElementById(b.getAttribute('data-toggle-password'));if(i)i.type=i.type==='password'?'text':'password'})});
})();
"""

# 样式 / 脚本文件名带内容指纹：Keycloak 给主题资源的缓存期很长，文件名不变时浏览器（含 Tomo 桌面端）会一直用旧样式。
CSS_NAME = "ai." + hashlib.sha256(CSS.encode()).hexdigest()[:10] + ".css"
JS_NAME = "ai." + hashlib.sha256(THEME_JS.encode()).hexdigest()[:10] + ".js"


THEME_PROPERTIES = """# Pearnly 智能体入口（fatcc.com）的登录主题，只给 pearnly-ai 客户端用（客户端属性 login_theme）。""" + """
# """ + GENERATED + """
# 继承 pearnly：找回密码、设新密码、出错页沿用其模板与文案，只换外壳（template.ftl）与样式（resources/css/ai.<指纹>.css）；
# 登录页（login.ftl）重写为「上面显示账号 + 下面只有密码框」，与入口第一步是同一个页面的样子。
parent=pearnly
import=common/keycloak
styles=
locales=th,zh-CN,en,ja
# 不显示内容的过渡页（退出后自动跳回，info.ftl 在 pearnly 主题）用本主题的样式表和标题，底色与登录页一致。
pearnlyBlankCss=css/""" + CSS_NAME + """
pearnlyBlankTitle=CC
"""

TEMPLATE_FTL = """<#-- """ + GENERATED + """ -->
<#macro pnIco name><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><#if name == "eye"><path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6Z"/><circle cx="12" cy="12" r="3"/><#elseif name == "user"><path d="M20 21a8 8 0 0 0-16 0"/><circle cx="12" cy="7" r="4"/><#elseif name == "lock"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/><#elseif name == "mail"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/></#if></svg></#macro>
<#function pnLangShort tag><#if tag?starts_with("zh")><#return "中文"><#elseif tag == "th"><#return "ไทย"><#elseif tag == "en"><#return "English"><#elseif tag == "ja"><#return "日本語"><#else><#return tag></#if></#function>
<#macro registrationLayout bodyClass="" displayInfo=false displayMessage=true displayRequiredFields=false resetResult=false>
<!doctype html>
<html lang="${lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CC</title>""" + FAVICON + """<meta name="robots" content="noindex">""" + FONTS + """
<script>if(/^#pn/.test(location.hash))document.documentElement.classList.add('pn-auto')</script>
<link href="${url.resourcesPath}/css/""" + CSS_NAME + """" rel="stylesheet" />
<#if scripts??><#list scripts as script><script src="${script}" type="text/javascript"></script></#list></#if>
<script src="${url.resourcesPath}/js/""" + JS_NAME + """" defer></script>
</head>
<body class="${bodyClass}">
<canvas class="dots" aria-hidden="true"></canvas>""" + DEFS + """
<div class="page">
  <header class="top">
    <#if realm.internationalizationEnabled && locale.supported?size gt 1>
    <nav class="langs" aria-label="Language"><#list ["th", "zh-CN", "en", "ja"] as want><#list locale.supported as l><#if l.languageTag == want><a href="${l.url}" class="<#if l.languageTag == locale.currentLanguageTag>on</#if>">${pnLangShort(l.languageTag)}</a></#if></#list></#list></nav>
    </#if>
  </header>
  <section class="hero">
    <div class="card">""" + BRAND_MARK + """
      <#nested "header">
      <#if displayMessage && message?has_content && (message.type != 'warning' || !isAppInitiatedAction??)>
        <div class="auth-message ${message.type}" role="alert">${kcSanitize(message.summary)?no_esc}</div>
      </#if>
      <#nested "form">
      <#if displayInfo><div class="pn-info"><#nested "info"></div></#if>
      """ + CONTACTS + """
      <#assign site = "https://pearnly.com" + (locale.currentLanguageTag?starts_with("zh"))?then("/zh", (locale.currentLanguageTag == "en" || locale.currentLanguageTag == "ja")?then("/en", ""))>
      <p class="legal">${kcSanitize(msg("pearnlyAiLegal", '<a href="' + site + '/terms/" target="_blank" rel="noopener">' + msg("pearnlyAiTerms") + '</a>', '<a href="' + site + '/privacy/" target="_blank" rel="noopener">' + msg("pearnlyAiPrivacy") + '</a>'))?no_esc}</p>
    </div>
  </section>
  <div class="scene">""" + SCENE_WIDE + SCENE_PHONE + """</div>
</div>
</body></html>
</#macro>
"""

LOGIN_FTL = """<#-- """ + GENERATED + """ -->
<#-- 第二步：入口已把账号带过来（login_hint），这里只显示账号、输密码；「更换」就地改成可编辑的账号框。 -->
<#import "template.ftl" as layout>
<@layout.registrationLayout displayMessage=!messagesPerField.existsError('username','password'); section>
<#if section = "form">
  <form id="kc-form-login" action="${url.loginAction}" method="post" autocomplete="on" class="step">
    <#assign who = (login.username!'')>
    <#if who?has_content && !messagesPerField.existsError('username')>
      <div class="who" id="who"><span>${who}</span><button type="button" id="who-change">${msg("pearnlyAiChange")}</button></div>
      <#-- 密码保存在本页域名下，浏览器要在同一个表单里认出账号：type=hidden 会被密码管理器忽略，所以用不显示的只读文本框。 -->
      <input type="text" id="username" name="username" value="${who}" autocomplete="username" readonly style="display:none" />
    <#else>
      <input class="input" id="username" name="username" type="text" value="${who}" autocomplete="username" placeholder="${msg("pearnlyAiLogin")}" style="margin-bottom:10px" <#if !who?has_content>autofocus</#if> />
    </#if>
    <div class="field">
      <input id="password" name="password" type="password" autocomplete="current-password" placeholder="${msg("pearnlyPasswordPh")}" <#if who?has_content>autofocus</#if>
             aria-invalid="<#if messagesPerField.existsError('username','password')>true</#if>" />
      <button class="toggle-password" type="button" data-toggle-password="password" aria-label="${msg("pearnlyShowPassword")}"><@layout.pnIco name="eye" /></button>
    </div>
    <#if messagesPerField.existsError('username','password')>
      <span class="pn-field-error">${kcSanitize(messagesPerField.getFirstError('username','password'))?no_esc}</span>
    </#if>
    <input type="hidden" id="id-hidden-input" name="credentialId" <#if auth.selectedCredential?has_content>value="${auth.selectedCredential}"</#if> />
    <div class="form-split remember">
      <#if realm.rememberMe><label class="checkline"><input id="rememberMe" name="rememberMe" type="checkbox" <#if login.rememberMe?? || !(message?? && message.type == "error")>checked</#if> /> ${msg("pearnlyAiRemember")}</label><#else><span></span></#if>
      <#if realm.resetPasswordAllowed>
        <span class="forgot"><a class="link-btn" href="${url.loginResetCredentialsUrl?keep_before("?")}?client_id=${client.clientId?url("UTF-8")}&amp;kc_locale=${locale.currentLanguageTag?url("UTF-8")}">${msg("pearnlyForgot")}</a></span>
      </#if>
    </div>
    <button class="btn" id="kc-login" name="login" type="submit">${msg("pearnlyLoginBtn")}</button>
  </form>
</#if>
</@layout.registrationLayout>
"""

# 退出确认页：退出地址没带 id_token_hint 时身份服务会先要用户再点一次「注销」。用户 10-20 定任何产品退出都不出现这一页：
# 不显示内容（底色同登录页），加载即提交身份服务给的确认表单（session_code 原样带回）；禁用脚本时留原生按钮。
LOGOUT_CONFIRM_FTL = """<#-- """ + GENERATED + """ -->
<!doctype html>
<html lang="${lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CC</title>""" + FAVICON + """<meta name="robots" content="noindex">
<link href="${url.resourcesPath}/css/""" + CSS_NAME + """" rel="stylesheet" />
</head>
<body>
<form id="kc-logout-confirm" action="${url.logoutConfirmAction}" method="POST">
  <input type="hidden" name="session_code" value="${logoutConfirm.code}" />
  <noscript><button type="submit" name="confirmLogout" value="${msg("doLogout")}">${msg("doLogout")}</button></noscript>
</form>
<script>document.getElementById("kc-logout-confirm").submit();</script>
</body></html>
"""

# Keycloak 文案：只放 ai 主题新增的键，其余（密码、登录、忘记密码…）继承 pearnly 主题。
MESSAGES = {
    "zh_CN": {"pearnlyAiChange": "更换", "pearnlyAiLogin": "用户名或邮箱", "pearnlyAiRemember": "记住登录",
              "pearnlyAiLegal": "登录即表示您已阅读并同意 Pearnly 的{0}和{1}。", "pearnlyAiTerms": "服务条款", "pearnlyAiPrivacy": "隐私政策"},
    "th": {"pearnlyAiChange": "เปลี่ยน", "pearnlyAiLogin": "ชื่อผู้ใช้หรืออีเมล", "pearnlyAiRemember": "จดจำการเข้าสู่ระบบ",
           "pearnlyAiLegal": "การเข้าสู่ระบบถือว่าคุณยอมรับ{0}และ{1}ของ Pearnly", "pearnlyAiTerms": "ข้อกำหนดการให้บริการ",
           "pearnlyAiPrivacy": "นโยบายความเป็นส่วนตัว"},
    "en": {"pearnlyAiChange": "Change", "pearnlyAiLogin": "Username or email", "pearnlyAiRemember": "Remember me",
           "pearnlyAiLegal": "By logging in, you agree to Pearnly''s {0} and {1}.", "pearnlyAiTerms": "Terms of Service",
           "pearnlyAiPrivacy": "Privacy Policy"},
    # 日文（用户 2026-11-08）：只加这一种，现有文字与布局不动；用词同入口页（pearnly_control 术语表）
    "ja": {"pearnlyAiChange": "変更", "pearnlyAiLogin": "ユーザー名またはメールアドレス", "pearnlyAiRemember": "ログイン状態を保持",
           "pearnlyAiLegal": "ログインすると、Pearnly の{0}と{1}に同意したものとみなされます。", "pearnlyAiTerms": "利用規約",
           "pearnlyAiPrivacy": "プライバシーポリシー"},
}


def properties(values: dict) -> str:
    def esc(text):
        return "".join(c if ord(c) < 128 else f"\\u{ord(c):04x}" for c in text)
    return f"# {GENERATED}\n" + "".join(f"{k}={esc(v)}\n" for k, v in values.items())


def outputs() -> dict:
    files = {PAGE: PAGE_HTML, THEME / "theme.properties": THEME_PROPERTIES, THEME / "template.ftl": TEMPLATE_FTL,
             THEME / "login.ftl": LOGIN_FTL, THEME / "logout-confirm.ftl": LOGOUT_CONFIRM_FTL, THEME / "resources/css" / CSS_NAME: CSS + "\n", THEME / "resources/js" / JS_NAME: THEME_JS}
    for code, values in MESSAGES.items():
        files[THEME / f"messages/messages_{code}.properties"] = properties(values)
    return files


def main():
    check = "--check" in sys.argv
    stale = []
    wanted = outputs()
    for folder in (THEME / "resources/css", THEME / "resources/js", THEME / "resources/video"):   # 换了指纹的旧文件不留
        for old in (folder.glob("*") if folder.exists() else ()):
            if old not in wanted:
                if check:
                    stale.append(str(old.relative_to(ROOT)) + " (remove)")
                else:
                    old.unlink()
    for path, body in wanted.items():
        if check:
            if not path.exists() or path.read_text(encoding="utf-8") != body:
                stale.append(str(path.relative_to(ROOT)))
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    if stale:
        print("stale (run python3 scripts/build-ai-entry.py):\n  " + "\n  ".join(stale))
        sys.exit(1)
    print("ai entry: " + ("up to date" if check else f"wrote {len(outputs())} files"))


if __name__ == "__main__":
    main()
