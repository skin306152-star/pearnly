"""CC「设置 → 连接」的「云端 Express」一行（步 E，用户 11-16）：页面一侧的离线检查（读源码，不起浏览器），同 tests/test_assistant_ui.py。

- 挂在 Connections 里「Express 位置」那几行之后、只在 CC 桌面版（api）里；照 cc-settings-row / cc-status-line 的写法；
- 状态五种：未连接 / 正在连接 / 已连接 / 登录失败的原因（说不清时写「连接失败」，用户 01-02）/ 账号已在别处登录，词条沿用现有的；
- 「连接」弹窗：地址、账号由桥预填（cloud_prefill）、能改；**页面没有密码框、不把密码交给桥**（ADR-026 第 7 条，密码由桥弹 CC 原生小窗收）；
- 按钮调对桥动作：cloud_status / cloud_prefill / cloud_connect {host, port, user} / cloud_disconnect；失败不自动重试；
- 不往 localStorage、偏好、对话状态写任何东西；云端位置只读、没有「添加文件夹」；四语词条齐全。
- 配对块（CloudPairing）：连接成功或「···」→ 云端安装命令时挂上、调 cloud_pair_begin；只放命令（框内换行、整行可选）、复制、
  剩余时间，到 0 或被拒显示「已过期」+「重新生成」（再调 cloud_pair_begin）；准备失败按 code 一行事实；cloud_pair_status 报 paired
  即收起；命令（含一次性令牌）只在组件 state 里，不存、不打日志、不发服务端；长命令在 375 宽也不撑破布局。
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPA = ROOT / "frontend/assistant/src"
ROW = SPA / "components/cloud-express.tsx"
SETTINGS = SPA / "components/settings.tsx"
I18N = SPA / "i18n.ts"


def read(path):
    return path.read_text(encoding="utf-8")


class CloudExpressRow(unittest.TestCase):
    def test_the_connections_page_has_three_groups_in_a_fixed_order(self):
        # 用户 11-24 审定：站点 → 账本（MR.ERP → 本地 Express → 云端 Express）→ 电脑；站点行下不再写「Express」小字
        settings = read(SETTINGS)
        connections = settings.split("function Connections(", 1)[1].split("\nfunction ", 1)[0]
        self.assertEqual(settings.count("<CloudExpressRow api={api} />"), 1)
        self.assertIn("<CloudExpressRow api={api} />", connections)
        # 每类一行（用户 12-16）：在本地 Express 那一行（连同它收起的位置、以前授权的文件夹）之后、电脑之前
        self.assertLess(connections.index('"remove_place", { path }'), connections.index("<CloudExpressRow"))
        self.assertLess(connections.index("companyFolders && legacy.length > 0"), connections.index("<CloudExpressRow"))
        self.assertLess(connections.index("</Collapsible>"), connections.index("<CloudExpressRow"))
        self.assertLess(connections.index("<CloudExpressRow"), connections.index("<PoolComputers inDesktop />"))
        self.assertIn('import { Caret, CloudExpressRow } from "@/components/cloud-express";', settings)

    def test_local_express_is_renamed_and_its_folders_start_collapsed(self):
        settings = read(SETTINGS)
        connections = settings.split("function Connections(", 1)[1].split("\nfunction ", 1)[0]
        # 第二车（12-16）每类一行：收起时只这一行，点开才列文件夹；还没找到 Express 时一直开着
        self.assertIn("const [openLocal, setOpenLocal] = useState(false);", connections)
        self.assertIn("const localOpen = openLocal || !roots.length;", connections)
        self.assertIn('{t("localExpress")}', connections)

    def test_each_state_shows_an_existing_status_word(self):
        text = read(ROW)
        line = text.split("export function cloudStatusLine", 1)[1].split("\n}\n", 1)[0]
        for state, word, tone in (('"connecting"', "st.status.connecting", '"connecting"'),
                                  ('"connected"', "st.status.online", '"online"'),
                                  ('"login_failed"', "loginReason(reason)", '"attention"'),
                                  ):
            self.assertIn(f"if (state === {state}) return {{ text: {word}, tone: {tone} }};", line)
        # 12-18 主会话：挂着需先注销时被挤（人按提示进去注销挤下了 CC 的连接）仍写需先注销，其余被挤写账号已在别处登录
        self.assertIn('if (state === "replaced") return { text: installLogoff ? st.cloudStep.logoff : op.reason.account_in_use, '
                      'tone: "attention" };', line)
        self.assertIn("const line = cloudStatusLine(state, status.reason, status.installLogoff, silent);", text)
        self.assertIn('return { text: st.notConnected, tone: "offline" };', line)
        # 12-22：远程桌面连着、云端 CC 没动静时照离线电脑写「连接中断」（同电脑列表的词），给「重新连接」，不给要它干活的按钮
        silent = line.index('if (state === "connected" && silent) return { text: st.status.offline, tone: "offline" };')
        self.assertLess(silent, line.index('if (state === "connected") return'))
        self.assertIn('const silent = state === "connected" && status.silent;', text)
        self.assertIn('{link && state === "connected" && !silent && (', text)
        self.assertIn('<span className="cc-status-line" data-status={line.tone} data-slot="cc-cloud-express-status">', text)
        self.assertIn('<span className="cc-status-dot" />', text)

    def test_the_more_menu_has_relogin_detail_disconnect_and_remove(self):
        text = read(ROW)
        menu = text.split("<DropdownMenuContent", 1)[1].split("</DropdownMenuContent>", 1)[0]
        order = ["{st.relogin}", "{st.installCommand}", "`${link.name || link.host} · ${link.user}`",
                 "`CC ${cloud.version}`", "{status.forget ? st.disconnect : st.remove}", "{st.remove}"]
        self.assertEqual([menu.index(item) for item in order], sorted(menu.index(item) for item in order))
        self.assertIn('<DropdownMenuItem variant="destructive" onSelect={disconnect}>', menu)
        # 11-28 用户：一个弹窗一次输完——「实操登录」两格并进连接弹窗，菜单里没有单独的「实操登录」
        self.assertNotIn("{op.expressLogin}", menu)
        self.assertNotIn("CloudOperatorLogin", text)

    def test_the_connect_dialog_takes_the_operator_login_too_and_may_leave_it_empty(self):
        text = read(ROW)
        dialog = text.split("export const CloudExpressConnect", 1)[1].split("export const CloudAddPlace", 1)[0]
        # 11-30 用户：下半段叫「Express 登录」（现有词条），上半段「远程连接」，两段层次对称；不再有「实操登录」
        self.assertIn('data-slot="cc-cloud-express-operator-title">{op.expressLogin}</div>', dialog)
        self.assertIn('{inline && <div className="text-body" data-slot="cc-cloud-express-remote-title">{st.remoteLink}</div>}', dialog)
        self.assertNotIn("operatorLogin", text)
        self.assertNotIn("operatorLogin", read(I18N))
        self.assertIn("if (operator && opUser.trim() && opPassword) {", dialog)   # 空着不报错、不拦
        self.assertIn('placeholder={status?.operatorRemembered ? "••••••••" : undefined}', dialog)
        # 12-28 用户：这两格只给云端代录用，代录不做云端时不出；开关只有 contracts.OPERATOR_LEDGERS 一处，由站点写进页面
        self.assertIn("const operator = inline && cloudOperator();", dialog)
        self.assertLess(dialog.index("{operator && ("), dialog.index('data-slot="cc-cloud-express-operator-title"'))
        self.assertEqual(dialog.count("{operator && ("), 1)
        page = (ROOT / "apps/pearnly_core/pearnly_core/www/assistant.py").read_text(encoding="utf-8")
        self.assertIn("context.cloud_operator = operator_contracts.operable(operator_contracts.LEDGER_CLOUD)", page)
        self.assertIn("window.pearnly_cloud_operator = {{ cloud_operator | tojson }};", (ROOT / "apps/pearnly_core/pearnly_core/www/assistant.html").read_text(encoding="utf-8"))
        self.assertIn("export const cloudOperator = () => window.pearnly_cloud_operator === true;", read(SPA / "lib/frappe.ts"))

    def test_whole_sentences_wrap_and_the_unremoved_one_comes_with_its_button(self):
        # D-231：整句提示放不下就换行（日文以前被「再検索」压住、窄窗口截断）；叫人重新连接的那句，还连着时行上也有这个按钮
        text = read(ROW)
        for slot in ('data-slot="cc-cloud-express-unremoved"', 'data-slot="cc-cloud-express-no-rdp"',
                     'data-slot={status.installLogoff ? "cc-cloud-express-logoff" : "cc-cloud-express-blocked"}'):
            self.assertIn('data-wrap=""', text[:text.index(slot)].rsplit("<span", 1)[1])
        self.assertRegex(read(SPA / "globals.css"), r"\.cc-status-line\[data-wrap\] \{[^}]*white-space: normal;")
        self.assertIn('silent || (state === "connected" && status.removeFailed))', text)

    def test_old_desktops_without_the_actions_get_no_row(self):
        text = read(ROW)
        self.assertIn("if (!value.ok) return null;", text)
        self.assertIn("if (!status) return null;", text)

    def test_buttons_call_the_right_bridge_actions(self):
        text = read(ROW)
        self.assertIn('api.call("cloud_status")', text)
        self.assertIn('api.call("cloud_prefill")', text)
        # 新桌面版（connect_dialog）：一个弹窗交地址、用户名、密码（只在填了时带），带 inline；旧版不带密码、桥弹原生小窗
        self.assertIn('api.call("cloud_connect", { host, port, user: user.trim(), inline: true, ...(password ? { password } : {}) })', text)
        self.assertIn('api.call("cloud_connect", { host, port, user: user.trim() })', text)
        self.assertIn('api.call("cloud_operator_authorize", { connection: "default", inline: true, username: opUser.trim(), password: opPassword })', text)
        self.assertIn('api.call("cloud_rescan")', text)
        self.assertIn('api.call("cloud_add_place", { path: path.trim() })', text)
        self.assertIn('api.call("cloud_disconnect")', text)
        # 11-28 用户：断开只断开；「移除」才删连接与密码，桥 cloud_status 回 forget 才出
        self.assertIn('api.call("cloud_forget")', text)
        self.assertIn('{status.forget && (', text)
        # 旧桌面版的断开连同连接与密码一起删（12-19 测试机 2）：菜单如实写「移除」，不写「断开连接」
        self.assertIn('{status.forget ? st.disconnect : st.remove}', text)
        self.assertIn("const inline = !!useDesktopFeatures().connectDialog;", text)
        self.assertIn("if (result.cancelled) return;", text)
        self.assertNotIn("setTimeout", text)

    def test_the_dialog_shows_progress_and_the_login_failure_reason(self):
        text = read(ROW)
        dialog = text.split("export const CloudExpressConnect: FC", 1)[1].split("\n};\n", 1)[0]
        self.assertIn('if (state === "connected") return onClose(true);', dialog)
        self.assertIn("setError(loginReason(status.reason));", dialog)
        self.assertIn("[reason] ?? st.linkFailed;", text)  # 说不清原因：没碰到 Express 账号，不写「Express 登录失败」
        self.assertIn("setError(op.reason.account_in_use);", dialog)
        self.assertIn("{st.connecting}", dialog)
        self.assertIn('placeholder={status?.remembered ? "••••••••" : undefined}', dialog)

    def test_only_a_status_read_after_the_new_connection_started_counts(self):
        # 12-27 整批审查 S4：重新登录时旧连接还是「已连接」，中途来过一次刷新就被当成这次的结果、弹窗提前关。
        # 桥在回 cloud_connect 之前已经换好连接：回来以后重取一次状态，从那一份起才等结果
        text = read(ROW)
        dialog = text.split("export const CloudExpressConnect: FC", 1)[1].split("\n};\n", 1)[0]
        submit = dialog.split("const submit = async () => {", 1)[1].split("\n  };\n", 1)[0]
        self.assertLess(submit.index('api.call("cloud_connect"'), submit.index("const now = await reload();"))
        self.assertLess(submit.index("const now = await reload();"), submit.index("setWaiting(true);"))
        self.assertIn("if (!waiting || !status) return;", dialog)
        self.assertNotIn("before", re.sub(r"//.*", "", dialog))
        # 等的时候「连接」按钮一直不能再点：重取状态那一下也算在忙
        self.assertLess(submit.index("const now = await reload();"), submit.rindex("setBusy(false);"))

    def test_an_answer_that_was_asked_for_earlier_never_replaces_a_later_one(self):
        # 12-27 合并头独立审查：换连接之前问的那次 cloud_status 若比重取的那次晚到，会把旧的「已连接」写回，弹窗提前关
        hook = read(ROW).split("export function useCloudStatus", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("const turn = ++asked.current;", hook)
        self.assertLess(hook.index("const turn = ++asked.current;"), hook.index('api.call("cloud_status")'))
        self.assertLess(hook.index("if (turn > shown.current) {"), hook.index("setStatus(found);"))
        self.assertIn("shown.current = turn;", hook)

    def test_a_connection_that_never_started_is_said_instead_of_waited_for(self):
        # 同一次审查：桥起不了连接时回 ok、状态一直是「未连接」，弹窗从没见过「正在连接」就一直转圈。
        # 人点的连接一起来就是「正在连接」；首次安装先不连、但带着在装的标记
        dialog = read(ROW).split("export const CloudExpressConnect: FC", 1)[1].split("\n};\n", 1)[0]
        submit = dialog.split("const submit = async () => {", 1)[1].split("\n  };\n", 1)[0]
        stopped = submit.split("const now = await reload();", 1)[1]
        self.assertIn('if (now?.state === "idle" && !now.installing && !now.step) return setError(st.linkFailed);', stopped)
        self.assertLess(stopped.index("setBusy(false);"), stopped.index("return setError(st.linkFailed);"))
        self.assertLess(stopped.index("return setError(st.linkFailed);"), stopped.index("setWaiting(true);"))

    def test_an_express_login_that_was_not_kept_leaves_the_dialog_open(self):
        # 12-27 整批审查 S5：代录登录没存上，原来报了错又照样等连接、连上就关窗，人以为存上了
        text = read(ROW)
        dialog = text.split("export const CloudExpressConnect: FC", 1)[1].split("\n};\n", 1)[0]
        failed = dialog.split("if (!saved.ok && !saved.cancelled) {", 1)[1].split("}", 1)[0]
        self.assertIn("setError(st.mrerpAuthorizeFailed);", failed)
        self.assertIn("return;", failed)

    def test_prefill_is_shown_and_editable(self):
        text = read(ROW)
        dialog = text.split("export const CloudExpressConnect: FC", 1)[1]
        self.assertIn("setAddress((now) => now || addressOf(found.host ?? \"\", found.port));", dialog)
        self.assertIn("setUser((now) => now || (found.user ?? \"\"));", dialog)
        self.assertIn("onChange={(e) => setAddress(e.target.value)}", dialog)
        self.assertIn("onChange={(e) => setUser(e.target.value)}", dialog)
        self.assertIn("{st.address}", dialog)
        self.assertIn("{st.username}", dialog)
        self.assertIn('{t("cancel")}', dialog)

    def test_passwords_stay_in_the_dialog_and_are_never_persisted(self):
        text = read(ROW)
        code = re.sub(r"//[^\n]*", "", text)
        for persisted in ("localStorage", "sessionStorage", "setPref", "prefs-sync", "managed-agents", "zustand", "indexedDB"):
            self.assertNotIn(persisted, code)
        # 只有连接弹窗与代录登录弹窗有密码框，提交后清空
        self.assertEqual(len(re.findall(r'type="password"', text)), 2)
        self.assertGreaterEqual(code.count('setPassword("")'), 2)

    def test_cloud_places_show_ledger_counts_with_rescan_and_add_folder(self):
        text = read(ROW)
        places = text.split("places.map((place) => (", 1)[1].split("))}", 1)[0]
        self.assertIn("st.ledgerCount(place.ledgers)", places)
        # 第二车排版（12-16 / 12-17）：「重新查找」「添加文件夹…」在行上的动作组里（同本地那行），点行开合看文件夹（向右缩进一档）
        actions = text.split('data-slot="cc-cloud-express-actions"', 1)[1].split("</div>", 1)[0]
        self.assertIn('data-slot="cc-cloud-express-rescan"', actions)
        self.assertIn('data-slot="cc-cloud-express-add-place"', actions)
        self.assertIn('<CollapsibleContent data-slot="cc-cloud-express-places">', text)
        self.assertIn('className="cc-settings-row ps-(--cc-settings-indent) text-body"', text)
        # 12-17 用户：同本地 Express 文件夹行，云端文件夹也能移除；只剩一个、云端没就绪时不能移除
        self.assertIn('onClick={() => finish(api.call("cloud_remove_place", { path: place.path }))}', text)
        self.assertIn("disabled={!ready || busy || places.length <= 1}", text)

    def test_address_helpers(self):
        text = read(ROW)
        self.assertIn("const DEFAULT_PORT = 3389;", text)
        self.assertIn("host && port && port !== DEFAULT_PORT ? `${host}:${port}` : host", text)
        self.assertIn(r'/^([^:\s]+):(\d{1,5})$/', text)

    def test_the_row_is_a_product_map_action_and_uses_the_kit(self):
        text = read(ROW)
        self.assertIn("// map: cloud-express\n", text)
        self.assertIn('from "@/components/ui/button"', text)
        self.assertIn('from "@/components/ui/dialog"', text)
        self.assertIn('from "@/components/ui/dropdown-menu"', text)
        self.assertIn('from "@/components/ui/input"', text)
        self.assertNotRegex(text, r"<(button|input)(?=[\s>/])")
        self.assertIn('import { ChevronRightIcon, CloudIcon, FolderIcon, MoreHorizontalIcon, XIcon } from "lucide-react";', text)
        self.assertIn('from "@/components/ui/collapsible"', text)

    def test_new_words_have_four_languages(self):
        text = read(I18N)
        for row in ('cloudExpress: "Cloud Express", address: "Address", account: "Account",',
                    'cloudExpress: "云端 Express", address: "地址", account: "账号",',
                    'cloudExpress: "Express บนคลาวด์", address: "ที่อยู่", account: "บัญชี",',
                    'cloudExpress: "クラウド Express", address: "アドレス", account: "アカウント",'):
            self.assertEqual(text.count(row), 1, row)
        self.assertEqual(text.count("localExpress:"), 4)   # 共用一组四语（第二车 12-16，t("localExpress")）
        for key in ("ledgerCount:", "relogin:",
                    "reconnect:", "reconnectConfirm:", "remoteLink:", "expressNotFound:", "pathNotUsable:", "loginReason:", "through:"):
            self.assertEqual(text.count(key), 4, key)


def pairing_block(text):
    return text.split("export const CloudPairing: FC", 1)[1].split("\n};\n", 1)[0]


class CloudPairingBlock(unittest.TestCase):
    def test_shown_after_connect_and_from_the_menu(self):
        text = read(ROW)
        # 只对旧桌面版（没有自动安装、cloud_status 不带 forget）自动给命令；新桌面版由桥用连接时启动程序装，命令只留在「···」
        self.assertIn("if (connected && !cloud && !status.installing && !status.forget) pair();", text)
        self.assertIn("onClose(true);", text)
        self.assertIn('<Dialog open onOpenChange={(v) => !v && onClose(false)}>', text)
        self.assertIn("{pairing !== null && <CloudPairing key={pairing} api={api} onDone={() => setPairing(null)} />}", text)
        menu = text.split("<DropdownMenuContent", 1)[1].split("</DropdownMenuContent>", 1)[0]
        self.assertIn('<DropdownMenuItem onSelect={pair} data-slot="cc-cloud-express-pair">', menu)
        self.assertIn("{st.installCommand}", menu)
        # 11-30：手动兜底只在已连接、云端此刻没在报状态、不在自动安装时出现
        self.assertIn('{state === "connected" && !cloud && !status.installing && (\n'
                      '                <DropdownMenuItem onSelect={pair} data-slot="cc-cloud-express-pair">', menu)
        # 断开连接即丢掉配对块
        disconnect = text.split("const disconnect = () => {", 1)[1].split("};", 1)[0]
        self.assertIn("setPairing(null);", disconnect)

    def test_begin_calls_the_bridge_and_shows_the_command(self):
        block = pairing_block(read(ROW))
        self.assertIn('void api.call("cloud_pair_begin").then((raw) => {', block)
        self.assertIn("setPair(pairOutcome(raw));", block)
        text = read(ROW)
        outcome = text.split("export function pairOutcome(", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('return { phase: "ready", command: value.command, expires: value.expires };', outcome)
        self.assertNotIn("token", outcome)
        # 命令：等宽代码块、框内换行、整行可选；只有命令、复制、剩余时间
        ready = block.split('{pair.phase === "ready" && (', 1)[1]
        self.assertIn('<CodeBlockContent wrap className="select-all">', ready)
        self.assertIn("{pair.command}", ready)
        self.assertIn("<CodeBlockCopyButton value={pair.command} />", ready)
        self.assertIn("{clock(left)}", ready)
        self.assertNotIn("st.", ready)
        self.assertNotIn("t(", ready.replace("select-all", ""))

    def test_copy_copies_the_whole_line(self):
        kit = read(SPA / "components/ui/code-block.tsx")
        self.assertIn(".writeText(value)", kit)
        self.assertIn("aria-label={copied ? ui.copied : t(\"copy\")}", kit)

    def test_pairing_buttons_match_the_page_buttons(self):
        # 同一页同一套按钮（前端验收 B74 / G01）：「重试」「重新生成」与上面「重新查找」「更换…」一样用默认尺寸的 outline，不用小号
        for slot in ("cc-cloud-express-retry", "cc-cloud-express-regenerate"):
            self.assertIn(f'<Button variant="outline" onClick={{begin}} data-slot="{slot}">', read(ROW))

    def test_countdown_runs_out_into_regenerate(self):
        text = read(ROW)
        self.assertIn("export const secondsLeft = (expires: number, now: number) => Math.max(0, Math.ceil(expires - now / 1000));", text)
        self.assertIn('export const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;', text)
        block = pairing_block(text)
        self.assertIn('if (left === 0) return setPair({ phase: "expired" });', block)
        self.assertIn("return () => clearInterval(tick);", block)
        expired = block.split('{pair.phase === "expired" && (', 1)[1].split("\n      )}", 1)[0]
        self.assertIn("{st.expired}", expired)
        self.assertIn('<Button variant="outline" onClick={begin} data-slot="cc-cloud-express-regenerate">', expired)
        self.assertIn("{st.regenerate}", expired)
        # 重新生成 = 再调 cloud_pair_begin（begin 里只有这一个桥动作）
        begin = block.split("const begin = useCallback(() => {", 1)[1].split("}, [api]);", 1)[0]
        self.assertEqual(re.findall(r'api\.call\("(\w+)"', begin), ["cloud_pair_begin"])
        # 配对被拒（令牌作废）按过期
        self.assertIn('else if (found.state === "failed") setPair((p) => (p.phase === "ready" ? { phase: "expired" } : p));', block)

    def test_failure_codes_have_one_line_each_group(self):
        text = read(ROW)
        self.assertIn('export const pairFailure = (code: string) => (code === "not_running" ? st.notConnected : st.cloudPackageFailed);', text)
        block = pairing_block(text)
        failed = block.split('{pair.phase === "failed" && (', 1)[1].split("\n      )}", 1)[0]
        self.assertIn("{pairFailure(pair.code)}", failed)
        self.assertIn('role="alert"', failed)
        self.assertIn("{st.retry}", failed)
        tomo = read(ROOT / "companion/src/companion/tomo_bridge.py")
        for code in ("no_package", "download_failed", "checksum", "write_failed", "not_running"):
            self.assertIn(code, tomo)

    def test_paired_collapses_the_block(self):
        block = pairing_block(read(ROW))
        self.assertIn('void api.call("cloud_pair_status").then((raw) => {', block)
        self.assertIn('if (found.state === "paired") done.current();', block)
        self.assertIn("api.onChanged(() => {", block)

    def test_command_stays_in_memory_and_no_password_box(self):
        text = read(ROW)
        code = re.sub(r"//[^\n]*", "", text)
        self.assertNotRegex(code, r"console\.|fetch\(|localStorage|sessionStorage|navigator\.sendBeacon|reportCaught|withReport")
        # 配对块里没有密码（密码框只在连接 / 代录登录弹窗，见 CloudExpressRow 的守护）
        self.assertNotRegex(pairing_block(code).lower(), r"password")
        # 卸载即丢：命令只在 CloudPairing 的 state 里
        self.assertIn('const [pair, setPair] = useState<Pair>({ phase: "preparing" });', text)
        self.assertEqual(code.count("pair.command"), 2)

    def test_long_command_wraps_inside_the_box(self):
        css = read(SPA / "globals.css")
        rule = css.split(".cc-cloud-pair {", 1)[1].split("}", 1)[0]
        self.assertIn("min-width: 0;", rule)
        self.assertIn("max-width: 100%;", rule)
        # 令牌一长串没有空格：代码块的网格列收成 minmax(0, 1fr)、任意处断行，不按最长一段撑宽
        self.assertIn(".cc-cloud-pair .cc-ui-code-block-code { grid-template-columns: minmax(0, 1fr); overflow-wrap: anywhere; }", css)
        self.assertIn(".cc-cloud-pair-line { display: flex; align-items: center; gap: var(--cc-space-12); min-width: 0; }", css)
        # 代码块自带：wrap 时 pre-wrap + 断词、框内可滚动、不设最小内容宽
        kit = read(SPA / "components/ui/code-block.tsx")
        self.assertIn("overflow-auto", kit)
        self.assertIn("data-wrap:whitespace-pre-wrap", kit)
        self.assertIn("in-data-wrap:min-w-0", kit)
        self.assertIn('className="cc-cloud-pair" data-slot="cc-cloud-express-pairing"', read(ROW))
        self.assertNotIn("white-space: nowrap", rule)

    def test_pairing_words_have_four_languages(self):
        text = read(I18N)
        for row in ('installCommand: "Cloud install command", expired: "Expired", regenerate: "Regenerate",',
                    'installCommand: "云端安装命令", expired: "已过期", regenerate: "重新生成",',
                    'installCommand: "คำสั่งติดตั้งบนคลาวด์", expired: "หมดอายุแล้ว", regenerate: "สร้างใหม่",',
                    'installCommand: "クラウドのインストールコマンド", expired: "期限切れ", regenerate: "再生成",',
                    'cloudPackageFailed: "Could not prepare the cloud install files",',
                    'cloudPackageFailed: "无法准备云端安装文件",',
                    'cloudPackageFailed: "เตรียมไฟล์ติดตั้งบนคลาวด์ไม่สำเร็จ",',
                    'cloudPackageFailed: "クラウドのインストールファイルを準備できませんでした",'):
            self.assertEqual(text.count(row), 1, row)


class OpenEverywhere(unittest.TestCase):
    """12-16 用户定：云端 Express 入口全开，所有部署、所有租户一样，不留开关（原 11-24 的 ``cc_desktop/cloud_entry`` 已删）。
    三处入口（设置里的一行、两处选择器的标签）与页面自动登记云端电脑都不再看服务端判定。"""

    CORE = ROOT / "apps/pearnly_core/pearnly_core"

    def test_no_switch_is_left_anywhere(self):
        self.assertFalse((self.CORE / "cc_desktop/cloud_entry.py").exists())
        for path in (self.CORE / "www/assistant.py", self.CORE / "www/assistant.html", self.CORE / "hooks.py", SETTINGS,
                     SPA / "components/company-picker.tsx", SPA / "lib/desktop.ts", SPA / "lib/frappe.ts",
                     ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/company-connect.js"):
            text = read(path)
            self.assertNotIn("pearnly_cloud_express", text, path)
            self.assertNotIn("cloud_entry", text, path)

    def test_all_entries_render(self):
        self.assertIn("<CloudExpressRow api={api} />", read(SETTINGS))
        self.assertIn("return kinds.length && listMode() !== \"operator\" ? [...kinds, CLOUD] : kinds;", read(SPA / "components/company-picker.tsx"))
        desktop = read(SPA / "lib/desktop.ts")
        self.assertEqual(desktop.count("registerCloud(api, tried)"), 2)
        connect = read(ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/company-connect.js")
        self.assertIn('const TABS = ["mrerp", "express", "express_cloud"];', connect)

    def test_cloud_folder_rows_line_up_with_the_local_ones(self):
        """12-16：云端行点开后的文件夹行与本地文件夹行同一列；12-17 本地文件夹行不再有年度的展开箭头，两边都直接从文件夹图标起。"""
        row = read(SPA / "components/cloud-express.tsx")
        place = row[row.index('data-slot="cc-cloud-express-place"'):]
        self.assertNotIn("<Caret", place[:place.index("<FolderIcon")])


class CloudReconnect(unittest.TestCase):
    """11-30 用户：被挤 / 未连接时行上一个「重新连接」；被挤时先用官方 AlertDialog 确认（会断开别处正在用的登录），一句话、不加标题。"""

    def test_reconnect_button_shows_when_pushed_out_or_not_connected(self):
        text = read(ROW)
        self.assertIn('const offerReconnect = link && (state === "replaced" || state === "idle" || silent || (state === "connected" && status.removeFailed)) && !status.step && !status.installing;', text)
        self.assertIn('onClick={() => (state === "replaced" ? setConfirming(true) : reconnect())}', text)
        self.assertIn("{st.reconnect}", text)

    def test_reconnect_uses_the_saved_password_and_opens_the_dialog_without_one(self):
        text = read(ROW)
        self.assertIn('api.call("cloud_connect", { host: link.host, port: link.port, user: link.user, inline: true })', text)
        self.assertIn('if (result?.code === "password_required") setDialog("connect");', text)

    def test_confirm_is_the_kit_alert_dialog_with_one_sentence(self):
        text = read(ROW)
        block = text.split("<AlertDialog open={confirming}", 1)[1].split("</AlertDialog>", 1)[0]
        self.assertIn("<AlertDialogTitle>{st.reconnectConfirm}</AlertDialogTitle>", block)
        self.assertIn('<AlertDialogCancel>{t("cancel")}</AlertDialogCancel>', block)
        self.assertIn("<AlertDialogAction onClick={reconnect}>{st.reconnect}</AlertDialogAction>", block)
        self.assertNotIn("AlertDialogDescription", block)
        self.assertIn('from "@/components/ui/alert-dialog";', text)

    def test_the_dialog_says_that_the_other_sign_in_will_end_only_after_being_pushed_out(self):
        # 12-26 用户：CC 有自己的云端会话，第一次连接不碰会计，不说；被挤下线后再连才说。同一句话、同一种确认框
        text = read(ROW)
        dialog = text[text.index("export const CloudExpressConnect"):text.index("export const CloudAddPlace")]
        self.assertIn('const press = () => (agreed.current || state !== "replaced" ? void submit() : setConfirming(true));', dialog)
        self.assertIn("onClick={press}", dialog)
        self.assertNotIn("onClick={() => void submit()}", dialog)
        block = dialog.split("<AlertDialog open={confirming}", 1)[1].split("</AlertDialog>", 1)[0]
        self.assertIn("<AlertDialogTitle>{st.reconnectConfirm}</AlertDialogTitle>", block)
        self.assertIn("<AlertDialogAction onClick={agree}>{st.connect}</AlertDialogAction>", block)
        self.assertNotIn("AlertDialogDescription", block)

    def test_provider_line_only_while_connected_or_not_connected(self):
        text = read(ROW)
        self.assertIn('{link && !step && !cloud && (state === "connected" || state === "idle") && (status.installLogoff || status.installBlocked) && (', text)

    def test_reconnect_words_have_four_languages(self):
        text = read(I18N)
        for row in ('reconnect: "Reconnect", reconnectConfirm: "The other sign-in will be disconnected", remoteLink: "Remote connection",',
                    'reconnect: "重新连接", reconnectConfirm: "别处的登录将断开", remoteLink: "远程连接",',
                    'reconnect: "เชื่อมต่อใหม่", reconnectConfirm: "การเข้าสู่ระบบที่อื่นจะถูกตัดการเชื่อมต่อ", remoteLink: "การเชื่อมต่อระยะไกล",',
                    'reconnect: "再接続", reconnectConfirm: "別の場所のサインインは切断されます", remoteLink: "リモート接続",'):
            self.assertEqual(text.count(row), 1, row)


class CloudInstallLogoff(unittest.TestCase):
    """11-30：安装连接登录后没握手（重连回同账号已断开的旧会话）→ 行下一行「需先注销云端登录」，只在已连接 / 未连接时显示。"""

    def test_logoff_line_shows_only_while_connected_or_not_connected(self):
        text = read(ROW)
        self.assertIn("{status.installLogoff ? st.cloudStep.logoff : st.cloudStep.provider}", text)

    def test_cloud_states_sit_under_the_host_in_the_cloud_row(self):
        # 11-30 用户：转圈与待处理状态放在云端这一行的副标题处，不另起一行（分不清是哪一行的状态）
        text = read(ROW)
        row = text.split('data-slot="cc-cloud-express-row"', 1)[1].split('data-slot="cc-cloud-express-toggle"', 1)[0]
        head = text.split('data-slot="cc-cloud-express-host"', 1)[1].split("{!link ? (", 1)[0]
        self.assertIn('data-slot="cc-cloud-express-step"', head)
        self.assertIn("<Spinner />", head)
        self.assertIn('"cc-cloud-express-logoff" : "cc-cloud-express-blocked"', head)
        self.assertNotIn('<div className="cc-settings-row text-muted-foreground text-body" data-slot="cc-cloud-express-step">', text)
        self.assertNotIn('<div className="cc-settings-row text-body" data-slot="cc-cloud-express-blocked">', text)
        self.assertTrue(row is not None)

    def test_replaced_while_waiting_for_the_sign_out_still_confirms_before_reconnecting(self):
        # 12-18 主会话：被挤时状态写需先注销，但「重新连接」照旧先弹挤掉确认（人可能还没注销完），不被吞掉
        text = read(ROW)
        self.assertIn('onClick={() => (state === "replaced" ? setConfirming(true) : reconnect())}', text)
        self.assertIn('const offerReconnect = link && (state === "replaced" || state === "idle" || silent || (state === "connected" && status.removeFailed)) && !status.step && !status.installing;',
                      text)

    def test_a_removal_the_cloud_did_not_carry_out_is_written_on_the_row(self):
        # 12-27 整批审查 C3：桥回 remove_failed（云端没删成、连接留着）→ 行名下照实写一行，四语
        text, bridge = read(ROW), read(ROOT / "companion/src/companion/tomo_bridge.py")
        self.assertIn('result["remove_failed"] = True', bridge)
        self.assertIn('return {"ok": False, "code": "cloud_not_removed"}', bridge)
        self.assertIn("removeFailed: value.remove_failed === true", text)
        self.assertIn('{link && !step && status.removeFailed && (', text)
        self.assertIn('data-status="attention" data-slot="cc-cloud-express-unremoved"', text)
        self.assertIn("{st.cloudStep.unremoved}", text)
        i18n = read(I18N)
        for words in ('unremoved: "CC on the cloud was not removed. Reconnect, then remove",',
                      'unremoved: "云端上的 CC 未移除，重新连接后再移除",',
                      'unremoved: "ยังไม่ได้นำ CC บนคลาวด์ออก เชื่อมต่อใหม่แล้วนำออกอีกครั้ง",',
                      'unremoved: "クラウド上の CC は削除されていません。再接続してから削除してください",'):
            self.assertEqual(i18n.count(words), 1, words)

    def test_logoff_words_have_four_languages(self):
        text = read(I18N)
        for row in ('provider: "Requires provider action", logoff: "Sign out of the cloud session first" },',
                    'provider: "需服务商处理", logoff: "需先注销云端登录" },',
                    'provider: "ต้องให้ผู้ให้บริการดำเนินการ", logoff: "ออกจากระบบคลาวด์ก่อน" },',
                    'provider: "プロバイダーの対応が必要", logoff: "クラウドからサインアウトしてください" },'):
            self.assertEqual(text.count(row), 1, row)


class CloudConnectByProgram(unittest.TestCase):
    """12-17 用户：连接弹窗「地址」换成「登录程序」，地址 / 端口 / 域读本机 Session.rdp；没有时不让填、提示先登录一次。"""

    def test_new_desktops_pick_the_program_and_old_ones_keep_the_address_box(self):
        text = read(ROW)
        self.assertIn('const fromProgram = typeof found.program === "string";', text)
        self.assertIn('api.call("cloud_pick_program")', text)
        self.assertIn("{program.name ? st.change : st.choose}", text)
        self.assertIn('data-slot="cc-cloud-express-address"', text)   # 旧桌面版照旧手填
        no_rdp = text.split('data-slot="cc-cloud-express-no-rdp"', 1)[1].split("</span>\n            )}", 1)[0]
        self.assertIn("{st.signInWithProgram}", no_rdp)
        self.assertNotIn("type=\"number\"", text)   # 端口 / 域不让手填
        self.assertIn("disabled={progress || !address.trim() || !user.trim()}", text)


class CloudAddPlacePicker(unittest.TestCase):
    """12-17 用户：「添加文件夹」从云端主机上点选；每次打开现取、已添加勾选不可选、移除后回到可选、云端变了跟着刷新。"""

    def test_each_open_asks_the_cloud_and_never_shows_an_old_listing(self):
        text = read(ROW)
        dialog = text.split("export const CloudAddPlace", 1)[1]
        self.assertIn('api.call("cloud_browse", { path: at })', dialog)
        self.assertIn("const shown = listing && at !== null && samePath(listing.path, at) ? listing : null;", dialog)
        self.assertIn("}, [api, ready, at, changes]);", dialog)   # 云端数据文件夹 / 账套数 / 查找时刻变了就重列
        self.assertNotIn("localStorage", dialog)

    def test_added_folders_are_ticked_and_disabled_from_the_live_places(self):
        dialog = read(ROW).split("export const CloudAddPlace", 1)[1]
        self.assertIn("const added = (entry: string) => places.find((place) => samePath(place.path, entry));", dialog)
        self.assertIn("<Checkbox checked={!!done || picked} disabled={!!done}", dialog)
        self.assertIn("!!added(path.trim())", dialog)

    def test_not_ready_and_offline_use_existing_status_words(self):
        dialog = read(ROW).split("export const CloudAddPlace", 1)[1]
        self.assertIn("{st.cloudStep.finding}", dialog)
        self.assertIn("{st.notConnected}", dialog)
        self.assertIn("{st.scanning}", dialog)
        self.assertIn("{st.noFolders}", dialog)


if __name__ == "__main__":
    unittest.main()
