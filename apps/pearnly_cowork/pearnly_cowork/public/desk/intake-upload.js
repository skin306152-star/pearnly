/* 二级页面：左边是识别回填（复核），右边是上传。四组选择在弹窗里选
 *（见 `intake-choices.js`），这一页只管上传与复核 —— 新建录入是这一页，
 *从列表点「复核」进来也是这一页，只是标题分别叫「上传」与「复核」。
 *
 * 版面照 ERP 的录入页：左边字段区、右边原件区（窄屏自动上下排，见 `intake.css`）。
 *
 *   · 上传：`p.upload_original`（post-file.js）：开了直传时原件直接传到谷歌存储（ADR-016），
 *     否则入口是 `pearnly_cowork.files.api.upload`（multipart + 幂等键），
 *     不经过框架的 `/api/method/upload_file`；归哪一份公司资料由服务端解析；
 *   · 回填：识别受理后拿到的记录读进左边字段（原生 FieldGroup）；
 *   · 复核：改完点「保存」，按记录版本写回（`history.api.save`，别人先改过就冲突回来）。
 *
 * 路由：`intake/new` 新建一批（弹窗口径在这一批里沿用，页面不跳路由，免得刚传完的
 * 清单和这一批的选择在跳转时丢掉）；`intake/new/<记录>`：复核已有记录（字段从记录读）。
 */
(() => {
	const p = frappe.pearnly;
	const FILES = "pearnly_cowork.files.api.";
	const OCR = "pearnly_cowork.ocr.api.";
	const HISTORY = "pearnly_cowork.history.api.";
	const PUSH = "pearnly_cowork.push.application.api.";
	const PENDING = "pearnly_cowork.assistant.pending_api.";
	// Express 的准备要再经小助手确认入口「确认发送」；MR.ERP 在服务端「提交」里一并确认。
	const EXPRESS_CONFIRM = "pearnly_cowork.companion.submission.confirm";
	const CONNECTIONS = "pearnly_cowork.connections.api.";
	const ROUNDTRIP = "pearnly_cowork.roundtrip.api.";
	const uuid = () => (crypto?.randomUUID ? crypto.randomUUID()
		: `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`);
	const STATES = {new: "Pending", uploading: "Uploading", uploaded: "Uploaded",
		submitting: "Submitting", waiting: "cowork.intake.waitingRoom", recognizing: "intake.status.recognizing",
		recognized: "intake.status.recognized", not_invoice: "not_invoice", failed: "Failed"};
	// 识别是后台排队做的：受理后按旧线上 `ocr-job-poll.ts` 的节奏轮询批次，直到有结论。
	//   成不成只听服务端的（排队 30 分钟没开始就过期，开始后做完或失败都有结论），页面自己不判超时：原来满 60 分钟写「失败」，
	//   服务端其实还在做，结果之后照样出现（限制整改 M15）。等满 60 分钟后改成一分钟问一次。
	// 识别有结论时服务端推一条「pearnly_ocr_work」，收到就立刻读结果；开始识别时推一条（带 reading），每读完一页也推一条
	// （带 pages_done），直接更新等候页上的「识别中 / 第几页」。
	// 轮询只作兜底：实时连接在线时 20 秒一次，连接不在时照旧 5 秒一次（2026-10-01 生产压测：每人同时等 6 份、每份每 5 秒
	// 读一次状态，上百人同时用时网页进程被这些读状态占满）。连续 4 次读不到状态才算失联。
	const POLL = {every_ms: 5000, pushed_ms: 20000, slow_after_ms: 60 * 60 * 1000, slow_ms: 60000, soft_fails: 4};
	const woken = new Map();  // 批次名 → 唤醒它的等待
	const progressed = new Map();  // 批次名 → 收到按页进度时调用
	const listen = () => {
		if (p.intake_ocr_listening || !frappe.realtime?.socket) return;
		p.intake_ocr_listening = true;
		frappe.realtime.on("pearnly_ocr_work", data => {
			if (data?.kind !== "cowork.invoice") return;
			if (data.status === undefined && data.reading) progressed.get(data.reference)?.({reading: true});
			else if (data.status === undefined && Number.isFinite(data.pages_done)) {
				progressed.get(data.reference)?.({pages_done: data.pages_done, checked: data.checked, to_check: data.to_check});
			} else woken.get(data.reference)?.();
		});
	};
	const poll_ms = () => (frappe.realtime?.socket?.connected ? POLL.pushed_ms : POLL.every_ms);
	$(document).on("app_ready", listen);
	if (frappe.app) listen();
	// 提交时识别暂时满（等不到名额锁、本租户排队已满、识别暂停）或一时查不到余额（计费服务排队、超时）：不当失败，
	// 排着自动重交（2026-09-30 生产压测：同时交 16 张就有被拒的；2026-10-01 独立复查：查不到余额原来不在里面，
	// 计费一抖发票就成片判失败）。每次隔 5 秒起、逐次加长到 30 秒，最多等 60 分钟；服务端拒收时整笔回滚，重交安全。
	// 余额不足（insufficient_balance）不在这里：那要用户充值，重交没用。
	const BUSY = new Set(["capacity_unavailable", "queue_full", "ocr_paused", "lookup_error"]);
	const RESUBMIT = {first_ms: 5000, max_step_ms: 30000, max_ms: 60 * 60 * 1000};
	// 批次状态：`saved` 有记录、`not_invoice` 没有发票；任务 `failed/uncertain/cancelled` 是失败；
	// 其余（受理、排队、运行、延后、识别中）都还在做。
	const FINISHED = new Set(["saved", "not_invoice"]);
	const BROKEN = new Set(["failed", "uncertain", "cancelled"]);
	// 一批一张记录都没出来时的收尾弹窗：全部不是发票 / 其余（见 `run_batch`；用户 12-18 同意拆成两句）
	const EMPTY_TEXT = {not_invoice: "intake.proc.noInvoice", failed: "intake.proc.failed"};
	// 旧线上同时识别 6 份（`dms-intake-invoice.ts` 的 worker 池）。
	const PARALLEL = 6;
	const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
	/* 复核字段照旧线上 `dms-intake-review-fields.ts`（ec2e5c95）：对方（进项看卖方、销项看买方）
	 * 名称与税号、单据号、票面日期、未税、税额、价税合计、另一方名称与税号、预扣税额；
	 * 分组与顺序照 ERP 采购页（用户 2026-09-27「排版做成一致」），并补上识别已读到、ERP 页也有的
	 * 对方地址 / 分店、票种、折扣、币种、备注（ERP 自己记账才用的入账日期、到期日、汇率等不加）。
	 * 表单字段名按「位置」取（party / other），存回记录时按进项 / 销项落到 seller_* / buyer_*。
	 * 日期改的是**票面日期** `date_raw`（佛历原样），公历 `date` 由服务端换算（改 `date` 会被覆盖）。 */
	const PARTY = direction => (direction === "sales"
		? {party: "buyer", other: "seller"} : {party: "seller", other: "buyer"});
	const FIELD_KEYS = direction => {
		const {party, other} = PARTY(direction);
		return {party_name: `${party}_name`, party_tax: `${party}_tax`, party_addr: `${party}_addr`,
			party_branch: `${party}_branch`, invoice_number: "invoice_number", date_raw: "date_raw", due_date: "due_date",
			document_type: "document_type", subtotal: "subtotal", vat: "vat", discount: "discount",
			total_amount: "total_amount", currency: "currency", notes: "notes",
			other_name: `${other}_name`, other_tax: `${other}_tax`, wht_amount: "wht_amount",
			direction: "direction", posting_payment_manual: "posting_payment_manual", posting_kind: "posting_kind",
			posting_item_type_manual: "posting_item_type_manual"};
	};
	const EDITABLE = Object.keys(FIELD_KEYS(""));
	// 票种码表与名称照共用层 `pearnly_core.tax_documents.codes`（ADR-0012，ERP 卡片同一份）。
	const DOCUMENT_TYPES = [["tax_invoice", "Tax Invoice"], ["simplified_tax_invoice", "Abbreviated Tax Invoice"],
		["receipt", "Receipt"], ["credit_note", "Credit Note"], ["payment_evidence", "Payment Evidence"],
		["order_evidence", "Order Evidence"], ["other", "Other"],
		// 借项通知单不是票种码（存的仍是完整税票，服务端换算）：判成它时照它显示，人能看见、能改（12-22）
		["debit_note", "Debit Note"]];
	// 空着要提醒的（旧版 `warnFields`）：单据号、价税合计、对方税号；销项的简易税票 / 收据可以没有买方税号。
	const ANONYMOUS_BUYER = new Set(["simplified_tax_invoice", "receipt"]);
	// 明细四列照旧版（名称 / 数量 / 单价 / 金额，键是 `price` / `subtotal`），能改、不能增删行；
	// 行级过账类型是新平台加的（Express 行级判据 `item_posting_kinds`），MR.ERP 批次不摆。
	// 仓库（11-08）：推往多仓 Express 账套（在用的仓 ≥ 2，CC 桌面版 1.12.18 起报）的票每行可选进哪个仓；空＝记住的 / 默认仓 / 主仓。
	// 单位（12-24 D-99）：票面写的原文，写账按它换算库存数量，读错了在这里改；空＝票面没写。
	const ITEM_COLUMNS = ["name", "qty", "unit", "price", "subtotal", "posting_kind", "location"];
	// 复核页上「会怎么写进 Express」单独一格的那几项（键同服务端 `express_rules.push.effect.rows`）
	const EFFECT_FIELDS = ["payment", "party", "account", "vat_expensed", "service_vat", "department"];
	const OPTIONAL_COLUMNS = new Set(["unit", "posting_kind", "location"]);  // 选回空＝不声明，从记录里去掉这一键
	// 过账类型是 `service` / `stock`（DocType 的 Select）：下拉的选项文案按术语表来。
	const KIND_OPTIONS = [{value: "", label: ""}, {value: "service", label: __("Service")},
		{value: "stock", label: __("Stock")}];
	const clone = value => JSON.parse(JSON.stringify(value ?? null));
	/** 主页面：服务端的合计、推送、学习都只认它（`contracts/history.py::extract_summary_fields` 同一判据）。 */
	const primary_index = pages => {
		const score = page => ["invoice_number", "total_amount", "seller_name", "date"]
			.filter(key => (page?.fields || {})[key]).length;
		const first = pages.findIndex(page => !page?.is_copy && !page?.is_duplicate
			&& ["invoice_number", "total_amount", "seller_name"].some(key => (page?.fields || {})[key]));
		if (first >= 0) return first;
		let best = -1;
		pages.forEach((page, index) => {if (score(page) > 0 && (best < 0 || score(page) > score(pages[best]))) best = index;});
		return best >= 0 ? best : (pages.length ? 0 : -1);
	};
	/** 这张票自己的原件页（实体页才能出图，去重、按页码），预览框按它串起来。 */
	const own_pages = record => {
		if (!record?.source_file || record.source_reference_kind !== "physical_page") return [];
		const indices = Array.isArray(record.source_page_indices) && record.source_page_indices.length
			? record.source_page_indices : (record.pages || []).map(page => page?.page_index);
		return [...new Set(indices.filter(Number.isInteger))].sort((a, b) => a - b);
	};
	/** 推送失败 / 退回原因 → 一句人话（`intake.error.<码>`）：小助手回报是 `[码] 原文`，服务端预检是 `码` 或 `码:细节`；
	 * 其余是服务端存的词条原文（英文原句或词条键，`push_state.source_text`），按看的人的语言再翻一次 ——
	 * 不能原样显示：原样就是存的那种语言（10-09：泰文界面出现英文原因）。翻不了的才原样。 */
	p.intake_push_reason = reason => {
		const text = String(reason || "").trim();
		const code = text.match(/^\[([A-Z0-9_]+)\]/)?.[1] || text.match(/^EXPRESS_MANUAL:\s*([a-z_]+)/)?.[1]
			|| text.match(/^([A-Za-z][A-Za-z0-9_]*)(?=$|[:;])/)?.[1];  // 「码; 原文」同「码:细节」（同 export_facts.reason_code）
		if (!code) return text ? __(text) : text;
		const account = code === "ACCOUNT_NOT_POSTABLE" && account_refusal(text);
		if (account) return account;
		const lacking = code === "low_confidence" && missing_items(text);
		if (lacking) return lacking;
		// 小助手回报的码是大写（`[ENTRY_NOT_BALANCED]`），词条有的是小写（`intake.error.entry_not_balanced`）：两种都认。
		for (const key of [`intake.error.${code}`, `intake.error.${code.toLowerCase()}`]) {
			const translated = __(key);
			if (translated !== key) return [translated, ...(code === "STOCK_INSUFFICIENT" ? stock_shortages(text) : unfit_lines(text))].join("\n");
		}
		// 代录停下的（`[OPERATOR_X]`）：同代录报告的原因句（同 `express_operator.feed.reason_line`）
		if (/^\[OPERATOR_/.test(text)) {
			if (code === "OPERATOR_STOPPED") return __("operator.end.stopped");
			const key = `operator.report.reason.${code.slice("OPERATOR_".length).toLowerCase()}`;
			const translated = __(key);
			return translated !== key ? translated : __("operator.report.reason.unknown");
		}
		// 小助手回报的「[码] 原文」没有词条：不露原文（12-03 NLT），同服务端 `export_facts.reason_text`
		return /^\[[A-Z0-9_]+\]/.test(text) ? __("Failed") : __(text);
	};
	/** 票上缺了哪几项（`low_confidence:<项>,<项>`）：同服务端 `express_rules.push.missing`（表与次序契约测试比对）；分不出的旧码回空，照原来那句。 */
	const MISSING = {supplier_missing: "guide_missing_supplier", customer_missing: "guide_missing_customer",
		invoice_no_missing: "guide_missing_number", date_missing: "guide_missing_date", total_missing: "guide_missing_total",
		subtotal_missing: "guide_missing_subtotal", vat_missing: "guide_missing_vat", lines_missing: "guide_missing_lines"};
	const missing_items = text => {
		const items = text.slice(text.indexOf(":") + 1).split(",");
		if (!items.every(item => Object.hasOwn(MISSING, item))) return "";
		const joiner = ["zh", "ja"].includes(String(frappe.boot.lang || "").slice(0, 2)) ? "、" : ", ";
		return __("intake.error.missing", [items.map(item => __(MISSING[item])).join(joiner)]).replace("..", ".");  // 英文「Document no.」后只留一个句点
	};
	/** 科目不能记账：同服务端 `express_rules.push.account_refusal`（自己选的科目 / 账套设置的科目两句，契约测试比对）。 */
	const ACCOUNT_SETTINGS = [["deferred_input_vat", /deferred input VAT account '(.*?)'/],
		["deferred_output_vat", /deferred output VAT account '(.*?)'/], ["receivable", /has no receivable account()/],
		["cash", /the cash account of this account set '(.*?)' is not postable/],
		["pay_method", /payment method '.*?': account '(.*?)' is not postable/]];
	const account_refusal = text => {
		for (const [use, pattern] of ACCOUNT_SETTINGS) {
			const found = text.match(pattern);
			if (found) return __("express.account.setting", [__(`express.account.use.${use}`), found[1]]).replace(/\s+/g, " ").trim();
		}
		const changed = text.match(/payment method '(.*?)': (?!account '.*?' is not postable)/);
		if (changed) return __("express.account.pay_method_changed", [changed[1]]);
		const chosen = text.match(/\baccount '(.+?)' is not a postable account/);
		return chosen ? __("express.account.chosen", [chosen[1]]) : "";
	};
	/** 库存不足逐件的说法（「物料 · 仓 01：需要 1，现有 0」）：同服务端 `express_rules.push.common.shortages_in_text` 的解析
	 * （「物料@仓 need 要 have 有[ item 行][ new]」用「, 」隔开，新物料那一格是品名、可能带空格），同 `export_facts.reason_text`。 */
	const stock_shortages = text => {
		const body = text.includes("): ") ? text.split("): ").slice(1).join("): ") : text.replace(/^\[[^\]]*\]\s*/, "");
		return body.split(", ").map(part => part.trim().match(/^(.+?)@(\S+) need (\S+) have (\S+)(?: item \S+)?(?: new)?$/))
			.filter(Boolean).map(([, item, loc, need, have]) =>
				__("intake.error.stockShort", [item.trim(), loc === "all" ? __("All") : loc, need, have]));
	};
	/** 换算后放不下的是哪一行、哪个数：同服务端 `book_questions.unfit_line` 的解析（``码:行号|数量|单位|换成的数|换成的单位|品名``）。 */
	const unfit_lines = text => {
		const [, detail] = text.match(/^ERR_(?:EXPRESS|MRERP)_LINE_QTY_UNIT:([^;]*)/) || [];
		const parts = (detail || "").trim().split("|");
		return parts.length === 6 ? [__("intake.error.unfitLine", [parts[0], parts[5], ...parts.slice(1, 5)])] : [];
	};
	/** 同一份原件识别出来的全部票（按原件内的顺序）：服务端一页最多 100 张，翻页取到底（一份 176 张的，原来第 101 张起切不到别的票）。 */
	p.intake_sibling_names = async source_file => {
		const size = 100, names = [];
		for (;;) {
			const rows = (await p.call(HISTORY + "workbench", {source_file, limit: size, start: names.length}))?.items || [];
			names.push(...rows.map(row => row.name));
			if (rows.length < size) return [...new Set(names)];
		}
	};
	/** 「录入中」的票此刻在等 Express 关闭（服务端读的时候算的只读字段 `push_waiting`，`push/express_wait.py`）→ 现成那句；
	 * 不在等的回空串。列表的悬浮说明与详情的提示行同用（2026-11-12：有人开着这本账套时网页只显示「录入中」）。 */
	p.intake_push_waiting = record => (record?.last_push_status === "pending" && record?.push_waiting === "express_open"
		? __("intake.error.ACCOUNT_BUSY_LOCKED") : "");
	/** 结果不明（写入已发出、没拿到结果）的原因码：会计去 ERP 核对后在复核页解除。 */
	const RESULT_UNKNOWN = /^(ERP_CONFIRMED_PUSH_RESULT_UNKNOWN|EXPRESS_MANUAL:\s*confirmed_push_unacked|confirmed_push_unacked|ERR_MRERP_READBACK_NOT_FOUND|ERR_MRERP_READBACK_NOT_LINKED|ERR_MRERP_LEGACY_MENU_UNVERIFIED)/;
	/** 这两种退回是「Express 已有 / 上一版还在」：会计核对后可以「仍然推送」（小助手认 `duplicate_confirmed`）。 */
	const SEND_ANYWAY = /^\[(DUPLICATE_CONTENT_DIFFERS|PRIOR_DOC_STILL_IN_ERP)\]/;
	/** 转账凭条 / 预扣税凭证录不录：这个租户选一次（`contracts/document_policy.py`）；选了不录入的只是说明。 */
	const POLICY_NEEDED = /^document_policy_needed_/;
	const POLICY_SKIPPED = /^document_policy_skip_/;
	/** 永续 / 混合库存账套的商品单没声明入账类型：这家公司选一次「走库存 / 记费用」（`push/express/goods_posting.py`）。 */
	const GOODS_POSTING_NEEDED = /^posting_needs_review/;
	/** 这家公司有多份账套覆盖单据日期：定时任务停下（T1），或自动推前判出多份同期账套（``book_many``，服务端排在
	 * ``auto_reasons`` 最前、截不掉）。列出候选账套，点了换到那份重推，推成了才记成这家公司这一组现用的
	 * （`assistant.pending_api.choose_account_set`，同待处理页）。 */
	const ACCOUNT_SET_AMBIGUOUS = "cowork.folder.account_set_ambiguous";
	/** 这家公司选过的那份账套此刻不在、只剩另一份（D-222）：同样列出可换的账套；它回来了定时任务自己接着推。 */
	const ACCOUNT_SET_AWAY = "cowork.folder.account_set_away";
	const book_many = record => record?.auto_class === "C" && !record.last_push_status && !record.last_push_reason
		&& String(record.auto_reasons || "").split(",").includes("book_many");
	/** 失败原因：有对应文案就用（`intake.error.<码>`），否则按原码查通用词条。 */
	const code_text = code => {
		if (!code) return "";
		for (const key of [`intake.error.${code}`, `intake.error.${String(code).toLowerCase()}`]) {
			const text = __(key);
			if (text !== key) return text;
		}
		return __(code);
	};
	// 原件页图：Cowork 自己的私有文件服务（PDF 与图片都从它出，见 `files.api.page`）。
	const page_url = (history, physical_page) => `/api/method/${FILES}page?`
		+ new URLSearchParams({history_name: history, physical_page: String(physical_page)});
	/** 编辑页（`new/<票>`）左边换成同一份原件的另一张票（翻原件页、下拉选发票）时，地址跟着换成那张票：
	 * 刷新、复制链接、截图都对得上那张票（2026-11-06：翻到第 1 张后地址还停在第 8 张，被当成第 8 张明细为空）。
	 * 只换地址（`replaceState`，不多一条后退记录），不重走路由：重走会把整页重画，这一批的下拉与原件串都丢了；
	 * 框架记的当前路由一起改，`frappe.get_route()` 与地址一致。换了回 true。 */
	p.intake_follow_route = (record_name, {router = frappe.router, history = window.history,
		location = window.location} = {}) => {
		const route = ["pearnly-intake", "new", record_name];
		const path = p.subroute(...route);
		if (!record_name || location.pathname === path) return false;
		history.replaceState(history.state, "", path + location.search + location.hash);
		router.current_route = route;
		router.current_sub_path = route.join("/");
		return true;
	};

	const size_text = bytes => {
		const value = Number(bytes) || 0;
		if (value < 1024) return `${value} B`;
		if (value < 1024 * 1024) return `${(value / 1024).toFixed(0)} KB`;
		return `${(value / 1024 / 1024).toFixed(1)} MB`;
	};

	/** 服务端的拒绝原因：优先 `_server_messages` 里那句，读不出来才退回状态码。 */
	const failure = (payload, status) => {
		try {
			for (const item of JSON.parse(payload?._server_messages || "[]")) {
				const message = JSON.parse(item)?.message;
				if (message) return String(message).replace(/<[^>]*>/g, "").trim();
			}
		} catch (error) {
			// 不是标准错误体（网关 502 之类）—— 下面按状态码说。
		}
		// 没有标准报错：按状态说现成的话（不把服务端异常原文 / 英文给人看，2026-10-09）。
		// 413 是站点请求体上限（共用层 `UPLOAD_MAX_BYTES` + 表单外壳）挡下的：照实说那个数（12-03，原来写 100 MiB，实际 40MB 就挡）。
		// 浏览器直传不经请求体，按原件存储上限收，那句在服务端（files/service.py，同一词条、数从共用层读）。
		if (Number(status) === 413) return __("upload.tooLarge", [Math.floor(frappe.boot.pearnly_upload_max_bytes / (1024 * 1024))]);
		return Number(status) ? __("intake.error.http", [status]) : __("intake.error.poll_unreachable");
	};

	/** 手机上的分区导航，照 ERP 采购页 `purchase-layout.js`：借 Desk 的 `form-tabs-list` 样式，
	 *  只负责滚到对应分区、滚动时标出当前分区，不切换 / 不隐藏内容，也不带 tab 角色；桌面不显示。 */
	const section_nav = (page, body, regions) => {
		const nav = $('<nav class="form-tabs-list pearnly-intake-nav">').insertBefore(body);
		const links = $('<ul class="nav form-tabs">').appendTo(nav);
		const scroller = body.closest(".main-section")[0] || document.scrollingElement;
		const head = $(page.wrapper).find(".page-head")[0];
		const mobile = window.matchMedia("(max-width: 767px)");
		let frame = 0, destroyed = false;
		const head_height = () => head?.getBoundingClientRect().height || 0;
		const top_offset = () => head_height() + (mobile.matches ? nav.outerHeight() : 0) + 8;
		const navigate = region => {
			const top = region.element[0].getBoundingClientRect().top - scroller.getBoundingClientRect().top - top_offset();
			scroller.scrollBy({top, behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
		};
		for (const region of regions) {
			const id = `pearnly-intake-${region.key}`;
			region.element.attr({id, "aria-label": region.label});
			region.item = $('<li class="nav-item">').appendTo(links);
			region.link = $('<button type="button" class="nav-link">').attr("aria-controls", id).text(region.label)
				.appendTo(region.item).on("click", event => {event.preventDefault(); navigate(region);});
		}
		const update = () => {
			frame = 0;
			if (destroyed) return;
			body[0].style.setProperty("--pearnly-intake-head-height", `${head_height()}px`);
			nav[0].style.setProperty("--pearnly-intake-head-height", `${head_height()}px`);
			for (const region of regions) region.item.toggle(region.element.is(":visible"));
			if (!mobile.matches) return;
			const threshold = scroller.getBoundingClientRect().top + top_offset() + 8;
			const shown = regions.filter(region => region.element.is(":visible"));
			let active = shown[0];
			for (const region of shown) {
				if (region.element[0].getBoundingClientRect().top <= threshold) active = region;
			}
			// 最后一个分区太短、顶不到判定线时，滚到底就算到了它。
			if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2) active = shown[shown.length - 1];
			for (const region of regions) {
				region.link.toggleClass("active", region === active);
				if (region === active) region.link.attr("aria-current", "location");
				else region.link.removeAttr("aria-current");
			}
		};
		const schedule = () => {if (!frame && !destroyed) frame = requestAnimationFrame(update);};
		scroller.addEventListener("scroll", schedule, {passive: true});
		window.addEventListener("resize", schedule);
		const observer = new ResizeObserver(schedule);
		observer.observe(body[0]);
		if (head) observer.observe(head);
		schedule();
		return {refresh: schedule, destroy: () => {
			destroyed = true;
			cancelAnimationFrame(frame); observer.disconnect();
			scroller.removeEventListener("scroll", schedule);
			window.removeEventListener("resize", schedule);
			nav.remove();
		}};
	};

	p.intake_new = async ({page, t, go, still_current, name}) => {
		let live = true;
		const rows = [];               // 本次进页面传的原件（识别状态就显示在这张表上）
		// 弹窗里选的那四组（`intake-choices.js`）：新建流程拿它当这一批的口径。
		const choice = name ? null : (p.intake_choice || null);
		let current = null;            // 正在复核的那张票（history detail）
		// 这一批识别出来的票（上传顺序；从列表点「复核」进来就只有那一张）与它们的详情缓存。
		let batch = [];
		let settled = Promise.resolve();  // 最近一次把票摆到表单上的赋值（`show_fields`）
		const details = new Map();
		// 预览框把这一批所有票的原件页串成一串：翻到哪张票的页，左边就切到那张票（旧版反向联动）。
		let sheet = [];
		// 左边这张票的编辑底稿：主页面字段的副本，与刚摆上去时的显示值（只写回改过的格子）。
		let working = null, original = null, shown = {}, shown_items = [], shown_direction = "";

		// 二级页面只做上传与复核：从「新建录入」弹窗进来的这一页是「上传」，
		// 从列表点「复核」进来的是「复核」。
		// 以第三方为准（用户 2026-09-26）：MR.ERP 不分服务 / 存货（旧线上 `mode_options`），
		// 这一批是 MR.ERP 就不摆「过账类型」（整票与明细行都不摆）；复核已有记录时不知道目标，照常显示。
		// 「仅识别」（用户 2026-09-26）：识别后导出复核工作簿，不推送；过账类型同样不摆，右上角是「导出」。
		// 从列表 / LINE 卡片打开已有的票：目标卡片记在票上（`intake_target`，新建时写入），没有弹窗里的选择可用。
		const opened = name ? await p.call(HISTORY + "detail", {name}).catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "intake-upload"); return (() => null)(caughtError); }) : null;
		// 带了记录号却取不到（记录已删、旧卡片）：框架已弹原生「找不到」，回到列表，不留一张空的编辑表单（11-15 线上）
		if (name && !opened) {
			if (still_current()) await go();
			return () => {};
		}
		const target = choice?.target || opened?.intake_target || "";
		const recognize_only = target === p.intake_targets?.RECOGNIZE_ONLY;
		const no_kind = target === "mrerp" || recognize_only ? 1 : 0;
		// 从列表 / LINE 卡片打开已有的票叫「编辑」（用户 2026-09-27：复核改为编辑）。
		const stage = name ? __("Edit") : __("Upload");
		page.set_title(stage);
		p.breadcrumbs({label: t("intake.title"), route: p.subroute("pearnly-intake"),
			trail: [{label: stage, route: ""}]});

		// 版面照 ERP 采购页（`purchase-layout.js`）：DOM 里原件区在前、字段在后 —— 桌面用网格把
		// 原件摆到右栏，手机按顺序纵排（原件在上）；手机上另有一条分区导航（原件 / 识别结果 / 明细）。
		const body = $("<div class='pearnly-intake-body'>").appendTo(page.main);
		const right = $("<section class='pearnly-intake-evidence'>").appendTo(body);
		const left = $("<div class='pearnly-intake-data'>").appendTo(body);
		const result_region = $("<section>").appendTo(left);
		const items_region = $("<section>").appendTo(left);
		const amounts_region = $("<section>").appendTo(left);
		const form = p.layout(result_region, [
			// 一批多张票时（一份多票 / 一页多票）在这里切换，旧版的「发票 i/n」；切走前先把改动存好。
			{fieldtype: "Select", fieldname: "invoice", label: t("intake.field.invoice"), options: [], hidden: 1,
				onchange: () => void pick_invoice(form.get_value("invoice"))},
			// 旧版的漏识别提示（可能漏识别发票），用官方的表单提示条。
			{fieldtype: "HTML", fieldname: "notice"},
			// 单据信息（ERP「详情」第一段：左边单号 / 日期 / 类型，右边业务类型与付款）。
			{fieldtype: "Data", fieldname: "invoice_number", label: t("intake.field.docNo")},
			{fieldtype: "Data", fieldname: "date_raw", label: t("intake.field.printedDate")},
			// 票种按全平台共用码表（ADR-0012）：决定抵不抵进项，复核要能纠正。
			{fieldtype: "Select", fieldname: "document_type", label: __("Document type"),
				options: [{value: "", label: ""}, ...DOCUMENT_TYPES.map(([value, label]) => ({value, label: __(label)}))]},
			{fieldtype: "Column Break"},
			// 进项 / 销项换了，对方就从卖方换成买方（字段跟着换位，不丢已填的值）。
			{fieldtype: "Select", fieldname: "direction", label: t("intake.field.direction"),
				options: [{value: "", label: ""}, {value: "purchase", label: t("intake.dir.purchase")},
					{value: "sales", label: t("intake.dir.sales")}], onchange: () => remap()},
			{fieldtype: "Select", fieldname: "posting_payment_manual", label: __("Payment Method"),
				options: [{value: "", label: ""}, {value: "cash", label: __("Cash")},
					{value: "credit", label: __("Credit")}]},
			// 票面的到期日（或单据日期加账期天数）：赊账写进账本；空着沿用对方档的账期
			{fieldtype: "Date", fieldname: "due_date", label: __("Due Date")},
			// 货品 / 费用（旧版复核屏的人工裁决，只对进项有意义）：空着＝按票面自动判断。
			{fieldtype: "Select", fieldname: "posting_item_type_manual", label: t("intake.field.itemType"),
				options: [{value: "", label: ""}, {value: "goods", label: t("intake.itemType.goods")},
					{value: "expense", label: t("intake.itemType.expense")}], hidden: 1},
			// 过账类型：这一张票自己的（默认＝入口预选 / 记录值），整票服务或整票存货。
			{fieldtype: "Select", fieldname: "posting_kind", label: __("Posting Kind"),
				options: KIND_OPTIONS, hidden: no_kind},

			// 对方（ERP 这一段没有标题，名字只在字段标签上说一次）：左边名称 / 地址，右边税号 / 分店
			// （与 ERP 采购单供应商一节同一套，11-01：原来左三格右一格）。
			{fieldtype: "Section Break"},
			{fieldtype: "Data", fieldname: "party_name", label: t("intake.field.seller")},
			{fieldtype: "Small Text", fieldname: "party_addr", label: __("Address")},
			{fieldtype: "Column Break"},
			{fieldtype: "Data", fieldname: "party_tax", label: t("intake.field.sellerTax")},
			{fieldtype: "Data", fieldname: "party_branch", label: __("Branch No")},
			// Express 的客户编号 / 供应商编号（12-14 用户：分店是主档信息）：同税号几个档时这一格必选、空着标必填，选了这一批同一题的票
			// 一起记上（各记在自己票上，不进记住的选择）；只有一个档、或没推往 Express 时不摆。不是票面字段，不进复核存的内容
			{fieldtype: "Select", fieldname: "party_code", label: __("cowork.choice.supplier"), hidden: 1,
				onchange: () => void choose_party()},
			// 会怎么写进 Express（只看，12-24）：没有要选的题时服务端按真正要写的那份给，见 `paint_effect`；左右各一半
			{fieldtype: "Section Break", fieldname: "effect_section", label: __("Express"), hidden: 1},
			...EFFECT_FIELDS.flatMap((key, index) => [...(index === EFFECT_FIELDS.length / 2 ? [{fieldtype: "Column Break"}] : []),
				{fieldtype: "Data", fieldname: `effect_${key}`, read_only: 1, hidden: 1}]),
			// 另一方（本方）：推送核对本方税号要用，ERP 页面上没有这一段，放在对方下面。
			{fieldtype: "Section Break"},
			{fieldtype: "Data", fieldname: "other_name", label: t("intake.field.buyer")},
			{fieldtype: "Column Break"},
			{fieldtype: "Data", fieldname: "other_tax", label: t("intake.field.buyerTax")},
			// 税费金额与备注：排在明细下面（ERP 同位置），渲染后整段移到 `amounts_region`。
			// 左栏币种、净额、折扣，右栏税额与合计（同 ERP 采购单「税费」一节，11-01：原来左二格右四格）。
			{fieldtype: "Section Break", label: __("Taxes and Charges"), fieldname: "amounts_section"},
			{fieldtype: "Data", fieldname: "currency", label: __("Currency")},
			{fieldtype: "Data", fieldname: "subtotal", label: t("intake.field.netAmount")},
			{fieldtype: "Data", fieldname: "discount", label: __("Discount Amount")},
			{fieldtype: "Column Break"},
			{fieldtype: "Data", fieldname: "vat", label: t("intake.field.vatAmount")},
			{fieldtype: "Data", fieldname: "wht_amount", label: t("intake.field.whtAmount")},
			{fieldtype: "Data", fieldname: "total_amount", label: t("intake.col.grandTotal")},
			{fieldtype: "Section Break", fieldname: "notes_section"},
			{fieldtype: "Small Text", fieldname: "notes", label: __("Remarks")},
		]);
		// 明细照 ERP 采购页的物料行：每行一个可折叠的原生小节（第一行展开），手机上不挤表格。
		// 明细能增删行（2026-09-28 压测：漏读的行补不上，明细合计对不上的票只能退回）。
		const items_form = p.layout(items_region, [
			{fieldtype: "Section Break", label: t("intake.nav.items"), fieldname: "items_section"},
			{fieldtype: "HTML", fieldname: "lines"},
			{fieldtype: "Button", fieldname: "add_line", label: __("Add Row"), click: () => {
				lines.push(add_line({name: "", qty: "", unit: "", price: "", subtotal: "", posting_kind: ""}, lines.length, null));
				sync_save();
			}},
			// 一次设好每一行的过账类型（11-06 按行选物料，评估 2026-11-06 第 15 节 C9）：原生弹窗 + 表格，写回各行，存法同逐行改
			{fieldtype: "Button", fieldname: "bulk_kind", label: __("Bulk Edit"), hidden: 1, click: () => bulk_kinds()},
		]);
		const bulk_kinds = () => {
			const kept = lines.filter(line => !line.removed);
			if (!kept.length) return;
			const label = value => KIND_OPTIONS.find(row => row.value === (value || ""))?.label || "";
			const places = warehouse_options.length ? [{value: "", label: ""}, ...warehouse_options] : null;
			const place_label = value => places?.find(row => row.value === (value || ""))?.label || "";
			const rows = kept.map(line => ({name: line.form.get_value("name") || "", posting_kind: line.form.get_value("posting_kind") || "",
				location: line.form.get_value("location") || ""}));
			const set_all = (column, value) => {
				for (const row of d.fields_dict.rows.df.data) row[column] = value;
				d.fields_dict.rows.grid.refresh();
			};
			const d = p.dialog(__("Bulk Edit"), [
				{fieldtype: "Select", fieldname: "all", label: __("Posting Kind"), options: KIND_OPTIONS,
					onchange: () => set_all("posting_kind", d.get_value("all") || "")},
				...(places ? [{fieldtype: "Select", fieldname: "all_location", label: __("Warehouse"), options: places,
					onchange: () => set_all("location", d.get_value("all_location") || "")}] : []),
				{fieldtype: "Table", fieldname: "rows", label: t("intake.nav.items"), cannot_add_rows: 1, cannot_delete_rows: 1,
					in_place_edit: 1, data: rows, fields: [
						{fieldtype: "Data", fieldname: "name", label: t("intake.item.name"), read_only: 1, in_list_view: 1, columns: places ? 4 : 6},
						{fieldtype: "Select", fieldname: "posting_kind", label: __("Posting Kind"), options: KIND_OPTIONS,
							in_list_view: 1, columns: places ? 3 : 4, formatter: value => p.escape(label(value))},
						...(places ? [{fieldtype: "Select", fieldname: "location", label: __("Warehouse"), options: places,
							in_list_view: 1, columns: 3, formatter: value => p.escape(place_label(value))}] : []),
					]},
			], __("Save"), async () => {
				const data = d.fields_dict.rows.df.data || [];
				await Promise.all(kept.map((line, index) => line.form.set_value("posting_kind", data[index]?.posting_kind || "")));
				if (places) await Promise.all(kept.map((line, index) => line.form.set_value("location", data[index]?.location || "")));
				d.hide();
				sync_save();  // 值都写上之后再重算要不要「保存」
			});
		};
		// 税费金额与备注放在明细下面（ERP `purchase-layout.js` 同法：定义在一张表单里，按分段挪到各自区域）。
		let moving = false;
		for (const section of form.sections) {
			if (section.df.fieldname === "amounts_section") moving = true;
			if (moving) section.wrapper.appendTo(amounts_region);
		}
		// 分区导航的名称照 ERP：附件 / 详情 / 明细。
		const nav = section_nav(page, body, [
			{key: "original", label: __("Attachments"), element: right},
			{key: "result", label: __("Details"), element: result_region},
			{key: "items", label: __("Items"), element: items_region},
		]);
		// 文件选择口：一个隐藏的原生 input（用 DOM 建，不写标签字符串 —— Desk 页面脚本不许手写
		// 通用控件标签，架构检查会拦），由紧挨着的那颗官方按钮（下面的 `pick`）点开。
		const file_input = $(document.createElement("input"))
			// 推到 ERP 的两张卡片还收我们导出的复核工作簿（.xlsx）：服务端认出往返表就按表解析，不走识别模型。
			.attr({type: "file", multiple: "multiple",
				accept: recognize_only ? "application/pdf,image/*" : "application/pdf,image/*,.xlsx"})
			.addClass("pearnly-upload-input");
		const uploader = p.layout(right, [
			{fieldtype: "Button", fieldname: "pick", label: __("Upload"),
				click: () => file_input.trigger("click")},
			{fieldtype: "HTML", fieldname: "picker"},
			// 原件预览框：共用层那一份（`pearnly_core/public/desk/viewer.js`，ERP 采购/销售
			// 用的是同一个），这里只交代页图从哪来。
			{fieldtype: "HTML", fieldname: "preview"},
			{fieldtype: "HTML", fieldname: "batch"},
		]);
		file_input.appendTo(uploader.fields_dict.picker.$wrapper);
		const preview = p.document_viewer(uploader.fields_dict.preview.$wrapper, {
			load: (row, number) => {
				const entry = row.sheet[number - 1];
				return {image: page_url(entry.record, entry.physical), pages: row.sheet.length};
			},
			// 翻页＝看原件；翻到另一张票的页，左边跟着切到那张票（旧版 `dms-intake-review.ts` 同一联动）。
			on_page: (row, number) => {
				const entry = row?.sheet?.[number - 1];
				if (entry && current && entry.record !== current.name) void open_record(entry.record, {from_viewer: true});
			},
		});

		// 没读到记录之前没有可复核的东西：字段一律只读（不给人改空气）。
		let reviewable = false, lines = [];
		let warehouse_options = [];  // 这张票推往的多仓账套在用的仓（`load_warehouses`），没有就不摆每行的「仓库」
		const set_reviewable = editable => {
			reviewable = editable;
			for (const field of EDITABLE) form.set_df_property(field, "read_only", !editable);
			for (const line of lines) {
				for (const column of ITEM_COLUMNS) line.form.set_df_property(column, "read_only", !editable);
				line.form.set_df_property("remove", "hidden", !editable);
			}
			items_form.set_df_property("add_line", "hidden", !editable);
			items_form.set_df_property("bulk_kind", "hidden", !editable || Boolean(no_kind));  // 能改且摆过账类型时才有
			items_region.toggle(Boolean(lines.length) || editable);
		};
		set_reviewable(false);
		items_region.hide();
		// 方向和付款方式在弹窗里已经选过，页面上仍然可改：复核要能纠正识别结果。
		for (const field of ["direction", "posting_payment_manual", "posting_item_type_manual"]) {
			form.set_df_property(field, "read_only", 0);
		}
		// 弹窗选的这一批口径先落在原生字段上（不另画一行提示），识别回填时再按记录对齐。
		if (choice) {
			// 目标 ERP 与账套不在页面上显示（用户 2026-09-26 / 09-27），推送按上传前的选择走。
			shown_direction = choice.direction || "";
			form.set_values({direction: choice.direction,
				posting_payment_manual: choice.payment, posting_kind: choice.posting_kind || ""});
		}

		const render_batch = () => {
			// 手上没有原件就不留一张空表：右侧那块地方是预览框的。
			uploader.fields_dict.batch.$wrapper.toggle(Boolean(rows.length));
			if (!rows.length) return;
			void p.table(uploader.fields_dict.batch.$wrapper, [__("Original Filename"),
				__("Original Size"), t("intake.col.status"), __("Note")], rows.map(row => [
				row.name,
				size_text(row.size),
				__(STATES[row.state] || row.state),
				row.message || "",
			]));
		};

		/* ── 复核：一张票一张票地看，字段写回这张票的主页面 ─────────────────────────
		 * 旧版一份文件里的几张票竖着排在同一块里、点哪张原件就跳到它的第一页；这里用原生
		 * 表单一次摆一张，上面的「发票」下拉与右边翻页都能换票。没有前端缓存层，所以换票前
		 * 先把改动存好（旧版是编辑留在内存、最后一步统一存）。 */
		/** 一行物料＝一个可折叠小节（ERP 采购页 `state.add_line` 同一组合：外层小节 + 里层字段组）。 */
		const add_line = (row, index, source = index) => {
			const wrapper = $("<div>").appendTo(items_form.fields_dict.lines.$wrapper);
			const outer = p.layout(wrapper, [
				{fieldtype: "Section Break", label: `${__("Item")} ${index + 1}`, collapsible: 1},
				{fieldtype: "HTML", fieldname: "item"},
			]);
			// 与 ERP 相同的原生间距类：手机上嵌套小节不叠三层边距，控件几何仍归框架。
			outer.sections[0].wrapper.addClass("px-0");
			outer.sections[0].columns.forEach(column => column.wrapper.addClass("px-0"));
			const line_form = p.layout(outer.fields_dict.item.$wrapper, [
				{fieldtype: "Data", fieldname: "name", label: t("intake.item.name"), read_only: !reviewable},
				{fieldtype: "Data", fieldname: "qty", label: __("Quantity"), read_only: !reviewable},
				{fieldtype: "Data", fieldname: "unit", label: __("Unit"), read_only: !reviewable},
				{fieldtype: "Column Break"},
				{fieldtype: "Data", fieldname: "price", label: __("Unit Price"), read_only: !reviewable},
				{fieldtype: "Data", fieldname: "subtotal", label: __("Amount"), read_only: !reviewable},
				// 过账类型与仓库成对同一行，单独一节
				{fieldtype: "Section Break"},
				{fieldtype: "Select", fieldname: "posting_kind", label: __("Posting Kind"), options: KIND_OPTIONS,
					hidden: no_kind, read_only: !reviewable},
				{fieldtype: "Column Break"},
				{fieldtype: "Select", fieldname: "location", label: __("Warehouse"),
					options: [{value: "", label: ""}, ...warehouse_options], hidden: warehouse_options.length ? 0 : 1,
					read_only: !reviewable},
				// 这一行会写成哪件物料、哪个科目（只看，见 `paint_effect`）
				{fieldtype: "Section Break"},
				{fieldtype: "Data", fieldname: "effect", label: __("Express"), read_only: 1, hidden: 1},
				// 删除单独一行（同 ERP 采购单物料行），不占右栏
				{fieldtype: "Section Break"},
				{fieldtype: "Button", fieldname: "remove", label: __("Delete"), hidden: !reviewable, click: () => {
					line.removed = true;
					wrapper.hide();
					sync_save();
				}},
			]);
			line_form.sections.forEach(section => section.wrapper.addClass("px-0"));
			line_form.sections.forEach(section => section.columns.forEach(column => column.wrapper.addClass("px-0 px-sm-3")));
			line_form.sections[0].body.addClass("mt-0 pt-0");
			line_form.set_values(row);
			outer.sections[0].collapse(index > 0 && source !== null);
			const line = {wrapper, form: line_form, source, removed: false, location: row?.location || ""};
			return line;
		};
		const show_items = items => {
			const list = Array.isArray(items) ? items : [];
			// 数量显示同复核卡（3.00 → 3）；没改过的格子不写回，记录里仍是识别原文（`collect_into`）
			shown_items = list.map(row => ({name: row?.name ?? "", qty: p.quantity_text(row?.qty), unit: row?.unit ?? "", price: row?.price ?? "",
				// 旧版：金额没有 `subtotal` 时显示 `amount`，改过就写回 `subtotal`。
				subtotal: row?.subtotal ?? row?.amount ?? "", posting_kind: row?.posting_kind || "", location: row?.location || ""}));
			items_form.fields_dict.lines.$wrapper.empty();
			lines = shown_items.map((row, index) => add_line({...row}, index));
			items_region.toggle(Boolean(lines.length) || reviewable);
			nav.refresh();
		};
		/** 把表单上**改过的**格子写进 `target`（没动的不写：显示用的回落值不能倒灌进记录）。 */
		const collect_into = (target, direction) => {
			const keys = FIELD_KEYS(direction);
			for (const field of EDITABLE) {
				const value = form.get_value(field) ?? "";
				if (String(value) === String(shown[field] ?? "")) continue;
				if (value === "") delete target[keys[field]];
				else target[keys[field]] = value;
				// 单据类型是人定的：另记一笔，识别判的借项 / 贷项不再作数（显示的就是判出来的，改掉它是一次明确的动作）
				if (field === "document_type") {
					if (value === "") delete target.document_type_manual;
					else target.document_type_manual = value;
				}
			}
			// 明细：原有的行只写改过的格子；新加的行写填了的格子；删掉的行去掉。一行都没动就不碰 `items`。
			const original_items = Array.isArray(target.items) ? target.items : [];
			const merge = (item, line, shown_row) => {
				const next = {...item};
				for (const column of ITEM_COLUMNS) {
					const value = line.form.get_value(column) ?? "";
					if (String(value) === String(shown_row[column] ?? "")) continue;
					if (value === "" && OPTIONAL_COLUMNS.has(column)) delete next[column];
					else next[column] = value;
				}
				return next;
			};
			const kept = lines.filter(line => !line.removed);
			const untouched = kept.length === original_items.length && kept.every((line, index) => line.source === index);
			if (untouched && (original_items.length || Array.isArray(target.items))) {
				target.items = original_items.map((item, index) => merge(item, kept[index], shown_items[index] || {}));
			} else if (!untouched) {
				target.items = kept.map(line => (line.source === null ? merge({}, line, {})
					: merge(original_items[line.source] || {}, line, shown_items[line.source] || {})))
					.filter(item => Object.keys(item).length);
			}
			return target;
		};
		const dirty = () => Boolean(working)
			&& JSON.stringify(collect_into(clone(working), shown_direction)) !== JSON.stringify(original);
		/** 空着要提醒的格子用官方的必填样式标出来（旧版标黄）；只提醒，不拦保存。 */
		const warn = (fields, direction) => {
			const exempt = direction === "sales" && ANONYMOUS_BUYER.has(fields.document_type);
			for (const field of ["invoice_number", "total_amount", "party_tax"]) {
				form.set_df_property(field, "reqd", field === "party_tax" && exempt ? 0 : 1);
			}
			mark_unsure(fields, direction);
		};
		// 识别重读后仍定不下来的栏（`unsettled`：栏 → 读出的值）：还是读出的值就用官方的出错样式（`df.invalid` → `set_invalid`）
		// 框出来，一改就去掉；不拦保存。字段刷新（改只读、必填）时 Frappe 只重算必填样式，所以一张票摆完后再上一次（`fill`）。
		const mark_unsure = (fields, direction) => {
			const unsure = fields.unsettled || {};
			for (const [field, key] of Object.entries(FIELD_KEYS(direction))) {
				const control = form.fields_dict[field];
				if (!control?.$wrapper) continue;
				const read = unsure[key];
				const mark = on => { control.df.invalid = on ? 1 : 0; control.set_invalid?.(); };
				mark(read !== undefined && String(fields[key] ?? "").trim() === String(read).trim());
				control.$wrapper.off("input.unsettled change.unsettled")
					.one("input.unsettled change.unsettled", "input, select, textarea", () => mark(false));
			}
		};
		/** 按进项 / 销项摆字段：对方是卖方还是买方，标签与取值都跟着换。 */
		const show_fields = (fields, direction) => {
			const {party, other} = PARTY(direction);
			form.set_df_property("party_name", "label", t(`intake.field.${party}`));
			form.set_df_property("party_tax", "label", t(`intake.field.${party}Tax`));
			form.set_df_property("other_name", "label", t(`intake.field.${other}`));
			form.set_df_property("other_tax", "label", t(`intake.field.${other}Tax`));
			const keys = FIELD_KEYS(direction);
			const values = {};
			for (const field of EDITABLE) values[field] = fields[keys[field]] ?? "";
			values.document_type = fields.document_type_manual || current?.note_kind || fields.document_type || "";
			// 票面日期没有时显示公历日期（旧版同）；识别没给出方向 / 付款 / 过账类型时退回弹窗那一组。
			values.date_raw = fields.date_raw || fields.date || current?.invoice_date || "";
			values.direction = direction;
			values.posting_payment_manual = fields.posting_payment_manual || choice?.payment || "";
			values.posting_kind = fields.posting_kind || current?.posting_kind || choice?.posting_kind || "";
			values.posting_item_type_manual = fields.posting_item_type_manual || "";
			form.set_df_property("posting_item_type_manual", "hidden", direction === "purchase" ? 0 : 1);
			shown = {...values};
			shown_direction = direction;  // 先记下，下面赋值触发的 onchange 就不会当成用户换了方向
			settled = Promise.resolve(form.set_values(values));
			warn(fields, direction);
		};
		/** 用户在复核页换了进项 / 销项：先把已填的按旧位置收进底稿，再按新位置摆出来。 */
		const remap = () => {
			const next = form.get_value("direction") || "";
			if (!working || next === shown_direction) return;
			collect_into(working, shown_direction);
			shown_items = [];
			show_fields({...working, direction: next}, next);
			show_items(working.items);
		};
		/** 推送失败 / 退回原因：红色官方表单提示条，带能接着做的按钮（查结果、选择、仍然推送）。
		 * 识别后的需复核原因不在录入口显示（用户 2026-10-02：容易漏，只提升识别质量、把结果显示出来）；
		 * 服务端照样算、照样存（`history/review.py`），有确定答案的入库时直接改。 */
		const show_notice = record => {
			const wrapper = form.fields_dict.notice.$wrapper.empty();
			const pushed = record?.last_push_status;
			const many = book_many(record);
			// 录入中、在等 Express 关闭：官方蓝色提示行（手机上没有悬浮，靠这一行）
			const waiting = p.intake_push_waiting(record);
			// CC 引导卡上拒绝的（这次不入账，等着录入 / 待处理都不列）：蓝条「已拒绝」，同一按钮区「撤回」回到等着录入（12-03）
			if (record?.guide_rejected && !pushed) {
				const row = $("<div class='form-message blue'>").appendTo(wrapper);
				$("<span>").text(__("Rejected")).appendTo(row);
				$("<button type='button' class='btn btn-xs btn-default ml-2'>").text(__("cowork.push.withdraw"))
					.on("click", event => void restore_rejected(record, $(event.currentTarget))).appendTo(row);
			}
			// 已放行、还在排队或正在写：可以撤回（误操作要能撤回，用户口径；不另确认）。正在写的记「撤回中」，这一轮没写进去就撤掉
			// （12-03 NLT #8，服务端读时补的 `push_withdrawing`）：撤回中只显示状态、不再给撤回
			if (pushed === "pending" && record?.push_withdrawing) {
				$("<div class='form-message blue'>").text(__("Withdrawing")).appendTo(wrapper);
			} else if (pushed === "pending" && record?.last_push_record && !recognize_only) {
				const row = $("<div class='form-message blue'>").appendTo(wrapper);
				$("<span>").text(waiting || t("intake.push.pending")).appendTo(row);
				$("<button type='button' class='btn btn-xs btn-default ml-2'>").text(__("cowork.push.withdraw"))
					.on("click", event => void withdraw(record, $(event.currentTarget))).appendTo(row);
			} else if (waiting) $("<div class='form-message blue'>").text(waiting).appendTo(wrapper);
			// 写成了、新建的对方档地址没写全：黄条说明没写进去的是哪一截（服务端读时补的 `push_note`，12-22）
			if (record?.push_note) $("<div class='form-message yellow'>").text(record.push_note).appendTo(wrapper);
			// 上次因为是借项 / 贷项通知单停下、人已把单据类型改掉（12-22）：那句原因不再成立，不显示，再点「提交」就是
			const released = /^(mrerp_)?(credit|debit)_note\b/.test(String(record?.last_push_reason || "")) && !record.note_kind;
			if ((record?.last_push_reason && !released && (pushed === "manual" || !pushed)) || many) {
				const reason = String(record.last_push_reason || ACCOUNT_SET_AMBIGUOUS);
				// 结果不明（服务端按推送记录判的 `push_unknown`，同录入列表；旧码照旧认）：黄条、先写「结果不明」，给「核对」（11-25）
				const unknown = Boolean(record.push_unknown) || RESULT_UNKNOWN.test(String(record.last_push_reason));
				const row = $(`<div class='form-message ${POLICY_SKIPPED.test(reason) ? "blue" : unknown ? "yellow" : "red"}'>`).appendTo(wrapper);
				// 原来那台电脑自己能核的只写「结果不明」：不叫人先去 Express 看；人点过停止的给「重试」。核不了的才问人（用户 12-24，同 ERP）
				const checks_itself = unknown && ["recheck", "checking"].includes(record.push_outlet);
				$("<span>").text([unknown ? __("Result unknown") : "", checks_itself ? "" : p.intake_push_reason(reason)].filter(Boolean).join(" · ")).appendTo(row);
				if (unknown && record.push_outlet === "recheck") {
					$("<button type='button' class='btn btn-xs btn-default ml-2'>").text(__("Retry"))
						.on("click", () => void recheck_unknown(record)).appendTo(row);
				}
				if (unknown && !checks_itself && record.last_push_record) {
					$("<button type='button' class='btn btn-xs btn-default ml-2'>").text(__("cowork.unknown.check"))
						.on("click", () => void resolve_unknown(record)).appendTo(row);
				}
				if (/^choice_needed/.test(String(record.last_push_reason)) && !recognize_only) {
					// 打开同一个提问弹窗（弹窗标题是每题的描述句）：按钮只写官方「选择」，不再用旧词「此账套仅需选择一次」（用户 12-15 / 12-17）
					$("<button type='button' class='btn btn-xs btn-default ml-2'>").text(__("Select"))
						.on("click", () => void submit({names: [record.name]})).appendTo(row);
				}
				if (SEND_ANYWAY.test(String(record.last_push_reason)) && !recognize_only) {
					$("<button type='button' class='btn btn-xs btn-default ml-2'>").text(__("cowork.review.send_anyway"))
						.on("click", () => void submit({names: [record.name], extra: {confirm_duplicate: 1}}))
						.appendTo(row);
				}
				if (POLICY_NEEDED.test(reason) && !recognize_only) {
					for (const value of ["enter", "skip"]) {
						$("<button type='button' class='btn btn-xs btn-default ml-2'>").text(__(`cowork.policy.${value}`))
							.on("click", () => void choose_policy(record, value)).appendTo(row);
					}
				}
				if (GOODS_POSTING_NEEDED.test(reason) && !recognize_only) {
					for (const value of ["stock", "service"]) {
						$("<button type='button' class='btn btn-xs btn-default ml-2'>").text(__(`cowork.policy.${value}`))
							.on("click", () => void choose_goods_posting(record, value)).appendTo(row);
					}
				}
				if ([ACCOUNT_SET_AMBIGUOUS, ACCOUNT_SET_AWAY].includes(reason) && !recognize_only) void show_account_sets(record, row);
			}
		};
		/** 这张票推往的 Express 账套在用的仓（两个以上才有，服务端 `connections.warehouses`）：每行「仓库」的选项；同一份账套只取一次。
		 *  取回来时已换了别的票就不动。 */
		const warehouse_views = new Map();
		const paint_location = line => {
			line.form.set_df_property("location", "options", [{value: "", label: ""}, ...warehouse_options]);
			line.form.set_df_property("location", "hidden", warehouse_options.length ? 0 : 1);
			if (line.location) line.form.set_value("location", line.location);  // 选项晚到：把这一行记着的值补回控件
		};
		const load_warehouses = async record => {
			const connection = record?.push_connection, account = record?.push_account_set;
			const key = record?.intake_target === "express" && connection && account ? `${connection}\n${account}` : "";
			if (key && !warehouse_views.has(key)) {
				warehouse_views.set(key, p.call("pearnly_cowork.connections.api.warehouses", {name: connection, account_set_key: account})
					.then(view => view?.warehouses || [])
					.catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "intake-upload"); return []; }));
			}
			const rows = key ? await warehouse_views.get(key) : [];
			if (current?.name !== record?.name) return;
			warehouse_options = rows.map(row => ({value: row.code, label: [row.code, row.name].filter(Boolean).join(" · ")}));
			for (const line of lines) paint_location(line);
		};

		// 复核表单「客户编号 / 供应商编号」一格（`push.application.service.party_field`）：这张票此刻的候选与答案
		let party_view = null, painting_party = false, connection_rows = null;
		/** 会怎么写进 Express：付款方式、对方编号、科目等各一格只读，对到的物料与各行科目写在明细那一行里。这页的字段说明收在问号里，
		 *  要点才看得见，所以不用说明。改了票面还没存的先收起来（写法要按存下的重算），存了重新取。 */
		let effect_shown = false;
		const paint_effect = effect => {
			const rows = new Map((effect?.head || []).map(row => [row.key, row]));
			// 人在上面选过、和要写的相同：不重复一遍（选的是「转账」这类账套自己的付款方式时仍写）
			const chosen = {cash: __("Cash"), credit: __("Credit")}[form.get_value("posting_payment_manual")];
			if (chosen && rows.get("payment")?.value === chosen) rows.delete("payment");
			form.set_df_property("effect_section", "hidden", rows.size ? 0 : 1);
			for (const key of EFFECT_FIELDS) {
				form.set_df_property(`effect_${key}`, "label", rows.get(key)?.label || "");
				form.set_df_property(`effect_${key}`, "hidden", rows.has(key) ? 0 : 1);
				form.set_value(`effect_${key}`, rows.get(key)?.value || "");
			}
			const kept = lines.filter(line => !line.removed);
			const aligned = effect?.lines && effect.names.length === kept.length;
			kept.forEach((line, index) => {
				const text = aligned && String(line.form.get_value("name") || "").trim() === effect.names[index].trim() ? effect.lines[index] : "";
				line.form.set_df_property("effect", "hidden", text ? 0 : 1);
				line.form.set_value("effect", text);
			});
			effect_shown = Boolean(effect);
		};
		let party_turn = 0;  // 同一张票接连取两次（存前、存后）：晚回来的旧结果不盖新的
		const load_party = async record => {
			const turn = ++party_turn;
			party_view = null;
			if (effect_shown) paint_effect(null);
			form.set_df_property("party_code", "hidden", 1);
			connection_rows ||= p.call(CONNECTIONS + "records", {limit: 100}).then(rows => rows || [])
				.catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "intake-upload"); return []; });
			const target = resolve_target(record, await connection_rows);
			if (target.connection?.adapter !== "express" || !target.args.account_set_key) return;
			const view = await p.call(PUSH + "choices", {history: record.name, connection: target.connection.name,
				account_set_key: target.args.account_set_key, posting_kind: record.posting_kind || undefined,
				options: "none"})
				.catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "intake-upload"); return null; });
			if (turn !== party_turn || current?.name !== record.name) return;
			if (view?.effect && !dirty() && !["success", "pending"].includes(record.last_push_status)) paint_effect(view.effect);
			if (!view?.party) return;
			party_view = {...view.party, target};
			const sales = String(view.party.subject || view.party.record_subject || "").startsWith("sales|");
			form.set_df_property("party_code", "label", __(`cowork.choice.${sales ? "customer" : "supplier"}`));
			form.set_df_property("party_code", "options", [{value: "", label: ""}, ...view.party.options.map(row => ({value: row.code,
				label: [row.code, row.name].filter(Boolean).join(" · ")}))]);
			form.set_df_property("party_code", "reqd", view.party.value ? 0 : 1);
			form.set_df_property("party_code", "hidden", 0);
			painting_party = true;
			try {
				await form.set_value("party_code", view.party.value || "");
			} finally {
				painting_party = false;
			}
		};
		const choose_party = async () => {
			const value = form.get_value("party_code") || "";
			if (painting_party || !party_view || !value || value === party_view.value) return;
			const {target} = party_view;
			// 第一次选：这一批同一题的票一起记上；已经选过再改：只改这一张（逐张可改，不动同组别的票）
			const histories = party_view.value ? [current.name] : batch;
			await p.call(PUSH + "apply_party", {histories: JSON.stringify(histories.slice(0, 200)), connection: target.connection.name,
				account_set_key: target.args.account_set_key, subject: party_view.subject || "", value}, "POST");
			party_view.value = value;
			form.set_df_property("party_code", "reqd", 0);
			void load_party(current);  // 换了对方档，会怎么写跟着变：重取
		};

		/** 把一张票摆到左边（识别回填、换票、保存后重读都走这里）。 */
		const fill = record => {
			const pages = Array.isArray(record.pages) ? record.pages : [];
			const index = primary_index(pages);
			working = clone(index >= 0 ? pages[index]?.fields || {} : {});
			original = clone(working);
			const direction = working.direction || choice?.direction || "";
			show_items(working.items);
			show_fields(working, direction);
			show_notice(record);
			set_reviewable(index >= 0);
			void Promise.resolve(settled).then(() => mark_unsure(working, direction));
			void load_warehouses(record);
			void load_party(record);
		};
		const detail = async record_name => {
			const record = await p.call(HISTORY + "detail", {name: record_name});
			details.set(record.name, record);
			return record;
		};
		const invoice_options = () => batch.map((record_name, index) => {
			const record = details.get(record_name) || {};
			return {value: record_name, label: [t("intake.review.invoice", index + 1, batch.length),
				record.invoice_no, record.seller_name].filter(Boolean).join(" · ")};
		});
		/** 这一批的票：读详情、把原件页串起来、摆出「发票」下拉（一张时不摆，旧版同）。 */
		const set_batch = async names => {
			batch = [...new Set(names)];
			const queue = batch.filter(record_name => !details.has(record_name));
			const worker = async () => {while (queue.length && live) await detail(queue.shift());};
			await Promise.all(Array.from({length: Math.min(PARALLEL, queue.length)}, worker));
			sheet = batch.flatMap(record_name => own_pages(details.get(record_name))
				.map(physical => ({record: record_name, physical})));
			form.set_df_property("invoice", "options", invoice_options());
			form.set_df_property("invoice", "hidden", batch.length > 1 ? 0 : 1);
		};
		const sheet_row = () => (sheet.length ? {file: `batch:${batch.join(",")}`, sheet,
			file_name: current?.filename || ""} : null);
		/** 换到某一张票：先存当前这张的改动，再摆新的；从下拉换的还要把原件翻到它的第一页。 */
		const open_record = async (record_name, {from_viewer = false} = {}) => {
			if (current && current.name !== record_name && dirty()) await save_review({quiet: true});
			current = details.get(record_name) || await detail(record_name);
			fill(current);
			// 从地址打开的编辑页：地址跟着左边这张票（新建上传的这一批地址是 `new`，不指哪张票，不动）。
			if (name && still_current()) p.intake_follow_route(current.name);
			if (form.get_value("invoice") !== record_name) form.set_value("invoice", record_name);
			// 右上角：提交＝把这一批推送出去（见 `submit`），仅识别的这一批是导出；保存只在改过时出现。
			sync_save();
			if (recognize_only) page.set_primary_action(__("Export"), () => void export_batch());
			else page.set_primary_action(__("Submit"), () => void submit());
			if (from_viewer) return;
			const first = sheet.findIndex(entry => entry.record === record_name);
			await preview.show(first >= 0 ? sheet_row() : null, first + 1);
			// 停在「要选择」的票（网页上关掉过弹窗，或 LINE / 定时任务停下的）：每次点进来同一弹窗自动再弹，关掉仍是失败（用户 12-16）。
			// 只在此刻确实还有要选的题时才弹（别处已答完的不弹、更不会不点「提交」就推出去）
			if (!recognize_only && !submitting && current?.name === record_name
				&& /^choice_needed/.test(String(current.last_push_reason || ""))
				&& !["success", "pending"].includes(current.last_push_status)) void ask_on_entry(current);
		};
		const pick_invoice = record_name => {
			if (record_name && record_name !== current?.name) void open_record(record_name);
		};

		/** 「保存」只在这张票有没存的改动时出现（用户 2026-09-26）。回填是异步的：等值都落进控件再比。 */
		const sync_save = () => void settled.then(() => {
			if (current && dirty()) {
				page.set_secondary_action(__("Save"), () => void save_review());
				if (effect_shown) paint_effect(null);
			} else page.clear_secondary_action();
		});
		// 字段改动（输入、下拉选中、明细行）都冒泡到页面：每次改完重算一次。
		$(page.body).on("input change awesomplete-selectcomplete", ".frappe-control", () => setTimeout(sync_save));

		/** 复核保存：把改过的格子写回**这张票的主页面**（服务端只认它），按记录版本防覆盖。 */
		const save_review = async ({quiet = false} = {}) => {
			if (!current || !working) return;
			const pages = clone(current.pages || []);
			const index = primary_index(pages);
			if (index < 0) return;
			pages[index] = {...pages[index], fields: collect_into(clone(working), shown_direction)};
			const saved = await p.call(HISTORY + "save",
				{name: current.name, pages, expected_version: current.record_version}, "POST");
			details.set(saved.name, saved);
			// 人改了名称，同一原件的其他草稿在服务端跟着改了（版本号变了）：丢掉旧的，后台重读。
			const followed = (saved.followed || []).filter(record_name => details.delete(record_name));
			if (followed.length) {
				void Promise.all(followed.map(record_name => detail(record_name).catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "intake-upload"); return (() => null)(caughtError); })))
					.then(() => form.set_df_property("invoice", "options", invoice_options()));
			}
			form.set_df_property("invoice", "options", invoice_options());
			if (current.name !== saved.name) return;
			current = saved;
			if (quiet) return sync_save();
			p.success(__("Saved"), "click");
			fill(current);
			sync_save();
		};

		/** 取一份复核工作簿（`roundtrip.api.export` 只收 POST）：成功给文件，失败给服务端原因。 */
		const request_workbook = async names => {
			const response = await fetch(`/api/method/${ROUNDTRIP}export`, {
				method: "POST", credentials: "same-origin",
				headers: {"X-Frappe-CSRF-Token": frappe.csrf_token},
				body: new URLSearchParams({names: JSON.stringify(names)}),
			});
			if (!response.ok) return {error: failure(await response.json().catch(() => null), response.status)};
			return {response};
		};
		/** 仅识别：把这一批识别出来的票导出（一次最多 100 张，多了分成几份下载）；先存好当前这张的改动。
		 *  工作簿要求每张票都能原样回导（缺金额等会被拒），一张不合格整份就出不来：这时逐张找出是哪几张，
		 *  其余照常导出，不合格的按「单号：原因」列出来（原因是服务端的原话）。 */
		const export_batch = async () => {
			if (!batch.length) return;
			if (dirty()) await save_review({quiet: true});
			const rejected = [];
			for (let index = 0; index < batch.length; index += 100) {
				const names = batch.slice(index, index + 100);
				let result = await request_workbook(names);
				if (result.error && names.length > 1) {
					const good = [];
					for (const record_name of names) {
						const single = await request_workbook([record_name]);
						if (single.error) rejected.push([record_name, single.error]);
						else good.push(record_name);
					}
					result = good.length ? await request_workbook(good) : null;
				} else if (result.error) {
					rejected.push([names[0], result.error]);
					result = null;
				}
				if (result?.response) await p.receive_file(result.response);
			}
			if (rejected.length) {
				frappe.msgprint({title: __("Export"), indicator: "orange", message: rejected.map(([record_name, reason]) =>
					`${p.escape(details.get(record_name)?.invoice_no || record_name)}：${p.escape(reason)}`).join("<br>")});
			}
		};

		/** 推到第一次选的目标（用户 2026-09-26）：票上记的连接 / 账套（新建时写入）优先，当场这一批用弹窗里的；
		 *  老票没记过目标、站点只有一条连接时用它（按连接默认账套）。所选账套由服务端按当前目录核对，
		 *  不再为推送现扫一次（用户 2026-09-27）。 */
		const resolve_target = (record, rows) => {
			const name = record.push_connection || choice?.connection || (rows.length === 1 ? rows[0].name : "");
			const connection = rows.find(row => row.name === name) || null;
			const account = record.push_account_set || (choice?.connection === name ? choice?.account_set_key : "") || "";
			return {connection, args: connection && account ? {account_set_key: account} : {}};
		};

		/** 幂等键＝这件事本身的指纹：同一份内容、同一目标重复提交是同一件事（服务端回原结果），
		 *  改过复核或换了目标就是新的一件事。没有安全上下文的哈希时退回随机键（只失去重放合并）。 */
		const stable_key = async (...parts) => {
			if (!crypto?.subtle) return uuid();
			const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify(parts)));
			return [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, "0")).join("");
		};
		const push_call = async (method, args) => {
			try {
				return {ok: true, message: (await frappe.call({method, args, type: "POST", silent: true})).message};
			} catch (error) { globalThis.pearnlyCaught?.(error, "intake-upload");
				return {ok: false, reason: failure(error, error?.status || "")};
			}
		};

		/** 整批提交的遮罩字（用户 12-16）：官方转圈（框架样式表的 `spinner-border`）+「正在逐页核对」+ 小字「核对无误后逐页写入」。 */
		// 冻结层原生只有一行文字（`frappe.dom.freeze` 把文字放进 `.freeze-message p.lead`）：用框架自带的 Bootstrap 工具类排成居中的一列
		// （转圈、主文字、小字水平居中，用户 12-17），不加自有样式
		const checking = () => `<span class="d-flex flex-column align-items-center text-center">`
			+ `<span class="spinner-border text-muted mb-3" aria-hidden="true"></span>`
			+ `<span>${p.escape(t("intake.submit.checking"))}</span>`
			+ `<small class="text-muted">${p.escape(t("intake.submit.checkingNote"))}</small></span>`;
		/** 整批提交期间一直是同一层遮罩：只有真要弹窗问人时才撤下（``asking``），问完再盖回；不用问的票不撤，遮罩不逐张闪（12-15）。 */
		const ask_unfrozen = async ask => {
			let lifted = false;
			try {
				return await ask(() => {
					if (lifted) return;
					lifted = true;
					frappe.dom.unfreeze();
				});
			} finally {
				if (lifted) frappe.dom.freeze(checking());
			}
		};

		/** 推存货进 Express 前，这份账套的存货科目组得定下来（每个账套选一次，用户 2026-09-28）：新建录入时
		 *  小助手还没读过这份账套、或 LINE 上组太多没法点选的，在这里用原生弹窗选一次。关掉弹窗 = 这份账套的票
		 *  这次先不推。同一次提交里每份账套只问一次。 */
		const stock_group_ready = async (target, asked) => {
			const account = target.args.account_set_key;
			const key = `${target.connection.name}\n${account}`;
			if (!asked.has(key)) {
				asked.set(key, (async () => {
					const view = await p.intake_targets.stock_group(target.connection, account);
					if (!p.intake_targets.stock_group_needed(view)) return true;
					frappe.dom.unfreeze();
					try {
						return await p.intake_targets.ask_stock_group(target.connection, account, view);
					} finally {
						frappe.dom.freeze(checking());
					}
				})());
			}
			return asked.get(key);
		};

		/** 票上没记账套（先「仅识别」、LINE / CC 传进来没定去向的）：用「新建录入」同一个弹窗（`intake-choices.js` 的 `account_only`）
		 *  问一次推往哪份账套。同一条连接（没定连接的算一组）一次提交只问一次；回 {connection, args}，关掉弹窗回 null（这批不推、票不变）。
		 *  推成 / 停在要人处理 / 排队后去向由账本投影抄到票上（`push_state.mirror`），推不成票不变，口径同 CC 待处理 `choose_account_set`。
		 *  票自己的进项 / 销项（``direction``）传进弹窗，「部门」格照它出（12-15）：部门因方向而异，所以按连接 + 方向各问一次；
		 *  选了部门回 ``department``，由调用方连同去向记到票上（`choose_batch_department`），推送时按它写。 */
		const account_ready = async (target, rows, asked, direction) => {
			const key = `${target.connection?.name || ""}\n${direction || ""}`;
			if (!asked.has(key)) {
				asked.set(key, (async () => {
					frappe.dom.unfreeze();
					try {
						const picked = await new Promise(resolve => {
							p.intake_create(t, value => resolve(value), {target: target.connection?.adapter || null,
								connection: target.connection?.name || null, direction: direction || null, on_close: () => resolve(null)})
								.catch(caughtError => { globalThis.pearnlyCaught?.(caughtError, "intake-upload"); resolve(null); });
						});
						const connection = picked && rows.find(row => row.name === picked.connection);
						return connection && picked.account_set_key
							? {connection, args: {account_set_key: picked.account_set_key}, department: picked.department || "",
								direction: picked.direction || ""} : null;
					} finally {
						frappe.dom.freeze(checking());
					}
				})());
			}
			return asked.get(key);
		};

		/** 推 MR.ERP 前，这份账套这张票会用到的导入菜单得定下来（每个账套每类单据选一次，用户 2026-09-28）。
		 *  同一次提交里每份账套、每个方向只问一次；关掉弹窗 = 这份账套的票这次先不推。 */
		const mrerp_menu_ready = async (target, direction, asked) => {
			const key = `${target.connection.name}\n${target.args.account_set_key}\n${direction || ""}`;
			if (!asked.has(key)) {
				asked.set(key, ask_unfrozen(asking => p.intake_targets.mrerp_menu_ready(target.connection,
					target.args.account_set_key, direction, {asking})));
			}
			return asked.get(key);
		};

		/** 结果不明：会计在 ERP 里核对后标「已入账」（可填 ERP 单号）或「未入账」（之后可重推）。 */
		/** 「录入 / 不录入」：记下这个租户对这一类的选择，再提交这一张（不录入的会停在说明上，不推）。 */
		const choose_policy = async (record, value) => {
			await p.call(HISTORY + "choose_document_policy", {name: record.name, value}, "POST");
			await submit({names: [record.name]});
		};

		/** 「走库存 / 记费用」：记下这张票推往的那家公司的商品单入账方式，再提交这一张。 */
		const choose_goods_posting = async (record, value) => {
			await p.call(PUSH + "choose_goods_posting", {history: record.name, value}, "POST");
			await submit({names: [record.name]});
		};

		/** 多份账套覆盖单据日期：原因旁列出候选账套（按钮就是账套名）。 */
		const show_account_sets = async (record, row) => {
			const found = await p.call(PENDING + "account_sets", {document: record.name});
			if (current?.name !== record.name || !$.contains(document.body, row[0])) return;
			for (const item of found?.account_sets || []) {
				$("<button type='button' class='btn btn-sm btn-default ml-2' data-account-set>").text(item.label || item.key)
					.on("click", () => void choose_account_set(record, item.key, row)).appendTo(row);
			}
		};

		/** 选一份：换到它重推这一张，推成了且多份同期时记成这家公司现用的；推不成的原因提示一下，单子回到可再选。请求回来前
		 * 这一行的账套按钮都禁用（连点不重复发；服务端照旧按 stale 兜底）。 */
		const choose_account_set = async (record, key, row) => {
			const buttons = row ? row.find("button[data-account-set]") : $();
			buttons.prop("disabled", true);
			let result;
			try {
				result = await p.call(PENDING + "choose_account_set", {document: record.name, account_set_key: key}, "POST");
			} finally {
				buttons.prop("disabled", false);
			}
			current = await detail(record.name);
			fill(current);
			sync_save();
			if (result?.reason) frappe.show_alert({message: p.escape(p.intake_push_reason(result.reason)), indicator: "red"});
		};

		/** 撤回排队中的推送（`push.application.api.withdraw`）：撤成了票回到「没推」，可以重推；不成的原因由服务端说。 */
		const withdraw = async (record, button) => {
			button.prop("disabled", true);
			try {
				const view = await p.call(PUSH + "withdraw", {name: record.last_push_record}, "POST");
				// 正在写的：记「撤回中」（这一轮写完没写进去才撤掉）；排队中的当场撤了
				frappe.show_alert(view?.withdrawing ? {message: __("Withdrawing"), indicator: "blue"}
					: {message: __("push.withdrawn"), indicator: "green"});
			} finally {
				current = await detail(record.name);
				fill(current);
				sync_save();
			}
		};

		/** 引导卡上拒绝的这张撤回：回到等着录入（服务端 `history.api.restore_rejected`，不重识别、不扣费），回来的那张照填。 */
		const restore_rejected = async (record, button) => {
			button.prop("disabled", true);
			try {
				await p.call(HISTORY + "restore_rejected", {name: record.name}, "POST");
			} finally {
				current = await detail(record.name);
				fill(current);
				sync_save();
			}
		};

		/** 结果不明、原来那台电脑能核的：交回它去核；它刚关了、移除了的，刷新后这里改成问人。 */
		const recheck_unknown = async record => {
			const found = await p.call("pearnly_cowork.push.recheck.retry", {history: record.name}, "POST");
			if (found?.outlet !== "ask") p.success(__("Entering"), "submit");
			current = await detail(record.name);
			fill(current);
			sync_save();
		};

		const resolve_unknown = record => new Promise(resolve => {
			const d = p.dialog(__("cowork.unknown.check"), [
				{fieldtype: "Select", fieldname: "outcome", label: __("cowork.unknown.outcome"), reqd: 1,
					options: [{value: "entered", label: __("cowork.unknown.entered")},
						{value: "not_entered", label: __("cowork.unknown.not_entered")}]},
				{fieldtype: "Data", fieldname: "docnum", label: __("cowork.unknown.docnum"),
					depends_on: "eval:doc.outcome=='entered'"},
			], __("Save"), async values => {
				await p.call(PUSH + "resolve_unknown", {name: record.last_push_record,
					entered: values.outcome === "entered" ? 1 : 0, docnum: values.docnum || ""}, "POST");
				d.hide();
				current = await detail(record.name);
				fill(current);
				sync_save();
				resolve(true);
			});
			d.onhide = () => resolve(false);
		});

		/** 推 Express 前，这张票在这份账套里要人选一次的（对方档 / 存货 / 费用科目 / 付款 / 抵进项 / 部门）先问齐。 */
		const express_choices_ready = (target, record, posting_kind, batch, closed) => ask_unfrozen(asking =>
			p.intake_targets.express_choices_ready(target.connection, target.args.account_set_key, record.name,
				posting_kind, {asking, batch, closed}));

		/** 提交＝推送（用户 2026-09-26）：右上角点一次，把这一批的票按顺序全部推出去（一张推完再下一张），
		 *  没有「确认」这一步。推完回列表，状态在列表上看（录入中 / 成功 / 待人工核对）；推不了的原因由服务端
		 *  记在票上，列表状态图标悬浮可看，这里不弹窗。已经推过或正在推的跳过。 */
		/** 点进停在「要选择」的票：此刻还有要选的题才走提交（提交那一步先弹题，选完才推）；没题了不弹、不推，等人点「提交」。 */
		const ask_on_entry = async record => {
			try {
				const rows = (await p.call(CONNECTIONS + "records", {limit: 100})) || [];
				const target = resolve_target(record, rows);
				if (!["express", "mrerp"].includes(target.connection?.adapter) || !target.args.account_set_key) return;
				const view = await p.call(PUSH + "choices", {history: record.name, connection: target.connection.name,
					account_set_key: target.args.account_set_key, options: "none"});
				if (view?.wait || !(view?.needed || []).length || current?.name !== record.name) return;
				await submit({names: [record.name]});
			} catch (caughtError) { globalThis.pearnlyCaught?.(caughtError, "intake-upload"); }
		};
		let submitting = false;
		const submit = async ({names = batch, extra = {}} = {}) => {
			if (!names.length || submitting) return;
			submitting = true;
			try {
				await submit_batch({names, extra});
			} finally {
				submitting = false;
			}
		};
		const submit_batch = async ({names, extra}) => {
			if (dirty()) await save_review({quiet: true});
			const rows = (await p.call(CONNECTIONS + "records", {limit: 100})) || [];
			const broken = [];  // 只有请求本身出错（网络 / 服务器异常）才会到这里；业务失败都记在票上
			const asked = new Map();  // 连接 + 账套 → 存货科目组是否已定
			const accounts = new Map();  // 没记账套的票：连接（没定的为空串）→ 弹窗选的去向（关掉为 null）
			// 同税号几个对方档（12-14 每批必选、不记忆）：这一次提交里同一题答过一次，同组后面的票照这个答案记在各自票上，不再弹；不存
			const party_batch = new Map();
			frappe.dom.freeze(checking());
			try {
				for (const record_name of names) {
					const record = await detail(record_name);  // 最新版本（刚保存过的也要按新版本推）
					if (["success", "pending"].includes(record.last_push_status)) continue;
					// CC 引导卡上拒绝过的：这次不入账，不推，结果里列出这一张（要录先撤回拒绝，12-14）；服务端提交同样拦
					if (record.guide_rejected) {
						broken.push([record, __("Rejected")]);
						continue;
					}
					const pages = Array.isArray(record.pages) ? record.pages : [];
					const fields = pages[primary_index(pages)]?.fields || {};
					let target = resolve_target(record, rows);
					// 没记账套的票（上传前没选定的老票、先「仅识别」、LINE / CC 传进来没定去向的）：不按连接默认账套猜，
					// 当场弹窗选一次（`account_ready`），选完这次就推；关掉弹窗这张不推、不改。以前仅识别的票空着键发出去，
					// 回「目录证据无效」，选的地方也没有（12-15）。
					if (!target.args.account_set_key) {
						const direction = fields.direction || record.direction || "";
						const chosen = await account_ready(target, rows, accounts, direction);
						if (!chosen) continue;
						if (chosen.department) {
							// 弹窗里选的部门连同这次去向记到这张票上，推送时按它写（`push.application.batch_department.fixed_for`）
							await p.call(PUSH + "choose_batch_department", {histories: JSON.stringify([record.name]),
								connection: chosen.connection.name, account_set_key: chosen.args.account_set_key, direction: chosen.direction,
								department: chosen.department}, "POST");
						}
						target = {connection: chosen.connection, args: chosen.args};
					}
					const intent = {history: record.name, connection: target.connection?.name || "",
						expected_history_version: record.record_version,
						expected_connection_revision: target.connection?.revision ?? 0, ...target.args,
						// 推的是这一张票自己的过账类型（复核改过就用改过的），没定就不猜。
						posting_kind: fields.posting_kind || record.posting_kind || choice?.posting_kind || undefined};
					const stock = [intent.posting_kind, ...(Array.isArray(fields.items) ? fields.items : [])
						.map(item => item?.posting_kind)].includes("stock");
					if (target.connection?.adapter === "express" && target.args.account_set_key && stock
						&& !(await stock_group_ready(target, asked))) continue;
					if (target.connection?.adapter === "mrerp" && target.args.account_set_key
						&& !(await mrerp_menu_ready(target, fields.direction, asked))) continue;
					let closed = false;
					// 要人选的项：Express 各类，MR.ERP 是抵不抵、没读到客户、定不出的付款与物料的单位（12-23）
					if (["express", "mrerp"].includes(target.connection?.adapter) && target.args.account_set_key
						&& !(await express_choices_ready(target, record, intent.posting_kind, party_batch, () => { closed = true; }))) {
						if (!closed) continue;  // 不是人关的（账套主档还在读，已提示过）：这张这次先不推，不记失败
						// 关掉弹窗没选（用户 12-16）：这张票在录入工作台是「失败」，点进去同一弹窗再弹，循环到选完。照常交一次准备，
						// 服务端按缺的选择记原因 ``choice_needed:<类>``（同定时任务停下的那个），不新造原因；已经是这个原因的不再记一遍
						if (!/^choice_needed/.test(String(record.last_push_reason || ""))) {
							await push_call(PUSH + "submit", {...intent, ...extra,
								request_key: await stable_key("prepare", {...intent, ...extra}, record.last_push_record || "")});
						}
						broken.push([record, p.intake_push_reason("choice_needed")]);
						continue;
					}
					// 键里带上一次推送记录：失败后再点提交是新的一次（会重推），连点两下仍是同一次。
					const submitted = await push_call(PUSH + "submit", {...intent, ...extra,
						request_key: await stable_key("prepare", {...intent, ...extra}, record.last_push_record || "")});
					if (!submitted.ok) {
						broken.push([record, submitted.reason]);
						continue;
					}
					const result = submitted.message || {};
					if (result.status === "rejected") {
						broken.push([record, result.reason || __("Rejected")]);
						continue;
					}
					// 上一次结果不明、还没核对：换了账套也没有另推（服务端 `prepare`），列出这一张，不静默
					if (result.blocked_reason === "unknown") broken.push([record, __("Result unknown")]);
					// 服务端没新建推送、回了已经成功的那条（同一张票别处已推成功）：告诉人，不再静默没反应。
					// 退回的原因照旧只记在票上（列表状态、复核页顶部），不弹窗（用户 2026-09-26）。
					if (result.status === "success" && result.name !== record.last_push_record) {
						broken.push([record, p.intake_push_reason("already_success")]);
					}
					if (result.status === "prepared" && target.connection?.adapter === "express") {
						const confirmed = await push_call(EXPRESS_CONFIRM, {name: result.name, expected_revision: result.revision,
							request_key: await stable_key("confirm", result.name, result.revision)});
						if (!confirmed.ok) broken.push([record, confirmed.reason]);
					}
				}
			} finally {
				frappe.dom.unfreeze();
			}
			await go();
			if (broken.length) {
				frappe.msgprint({title: __("Submit"), indicator: "red", message: broken.map(([record, reason]) =>
					`${p.escape(record.invoice_no || record.name)}：${p.escape(reason)}`).join("<br>")});
			}
		};

		/* ── 识别进度：白底 + 官方转圈（`p.waiting`，用户 2026-09-30「白屏加动画」，原来是整屏灰遮罩）。
		 * 不摆原件（用户 2026-10-08：只显示一张、几乎静止，没用）；进度只写真实阶段的最短词
		 * —— 上传中 / 排队中（已交给识别、还没从队列取出）/ 识别中（服务端开始识别时推的 `reading`）/ 第几页（多页文件，
		 * `pages_done`：开始读第 N 页时前 N−1 页已读完）；一次传多份时每个阶段后面跟真实份数。不估百分比。 */
		const progress = {rows: [], frozen: null};
		const row_pages = row => Math.max(1, Number(row.pages) || 1);
		const stage_of = row => {
			if (row.state === "new" || row.state === "uploading") return "uploading";
			return row.reading || Number(row.pages_done) > 0 ? "reading" : "queued";
		};
		const STAGE_TEXT = {uploading: () => t("intake.wait.uploading"), queued: () => t("intake.wait.queued"),
			reading: () => t("intake.status.recognizing"), done: () => t("intake.status.recognized")};
		const progress_lines = () => {
			const open = progress.rows.filter(row => !row.finished);
			if (progress.rows.length === 1 && open.length === 1) {
				const row = open[0], now = stage_of(row);
				// 各页都读完、在逐页重读：重读到第几页
				if (now === "reading" && row.to_check && Number(row.pages_done) >= row_pages(row)) {
					return [__("shell.wait.checking", [Math.min(Number(row.checked) || 0, row.to_check), row.to_check])];
				}
				// 多页文件读到第几页（第 N 页：已读完 N−1 页）
				return [now === "reading" && row_pages(row) > 1
					? t("intake.wait.page", Math.min(row_pages(row), (Number(row.pages_done) || 0) + 1), row_pages(row))
					: STAGE_TEXT[now]()];
			}
			// 失败的不计进「已识别」，也不另写一项
			const counts = {uploading: 0, queued: 0, reading: 0,
				done: progress.rows.filter(row => row.finished && row.state !== "failed").length};
			for (const row of open) counts[stage_of(row)] += 1;
			return [Object.keys(STAGE_TEXT).filter(key => counts[key]).map(key => `${STAGE_TEXT[key]()} ${counts[key]}`)
				.join(" · ")];
		};
		const paint_progress = () => {
			if (!live) return;
			if (!progress.frozen) progress.frozen = p.waiting(page, "");
			progress.frozen.update(progress_lines().join("\n"));
		};
		const end_progress = () => {
			progress.frozen?.done();
			progress.frozen = null;
		};

		/** 等一个识别批次出结论；读状态失败不弹窗（静默重试），连续读不到才算失联。 */
		const wait_batch = async (name, on_progress = null) => {
			if (on_progress) progressed.set(name, on_progress);
			try {
				return await poll_batch(name, on_progress);
			} finally {
				progressed.delete(name);
			}
		};
		const poll_batch = async (name, on_progress) => {
			const started = Date.now();
			let misses = 0;
			while (live) {
				let batch = null;
				try {
					batch = (await frappe.call({method: OCR + "detail", args: {name}, type: "GET", silent: true})).message;
					misses = 0;
				} catch (error) { globalThis.pearnlyCaught?.(error, "intake-upload");
					if (++misses >= POLL.soft_fails) return {state: "failed", last_code: "poll_unreachable"};
				}
				if (batch && (FINISHED.has(batch.state) || BROKEN.has(batch.state))) return batch;
				if (batch && on_progress) on_progress(batch);
				const pause = Date.now() - started > POLL.slow_after_ms ? POLL.slow_ms : poll_ms();
				await Promise.race([sleep(pause), new Promise(resolve => woken.set(name, resolve))]);
				woken.delete(name);
			}
			return null;
		};

		const recognize = async row => {
			row.state = "submitting"; render_batch();
			const params = choice
				// 没选的就不传（空串在合同里是「非法值」，不是「没选」）。
				? {direction: choice.direction, posting_kind: choice.posting_kind || undefined,
					payment: choice.payment || undefined,
					// 选的是哪张目标卡片也记上：之后打开复核页才知道是「提交」还是「导出」。
					target: choice.target || undefined,
					// 第一次选的推送目标记在票上，之后从列表进来提交也按它推（用户 2026-09-26）。
					...(choice.connection && !recognize_only
						? {connection: choice.connection, account_set_key: choice.account_set_key || undefined,
							// 这一批上传前预选的部门（12-15）：记在每张票上，推往同一份账套时按它写
							department: (choice.account_set_key && choice.department) || undefined} : {})}
				: {direction: form.get_value("direction") || undefined,
					posting_kind: current?.posting_kind || undefined,
					payment: form.get_value("posting_payment_manual") || undefined};
			let batch = null;
			try {
				const submit = () => p.call(OCR + "submit", {
					source_file: row.source,
					// 同一份原件重试识别沿用同一个键：服务端认得出"这不是新任务"。
					request_key: `${row.key}-ocr`,
					...params,
				}, "POST");
				let result = await submit();
				const began = Date.now();
				let step = RESUBMIT.first_ms;
				while (live && !result?.accepted && BUSY.has(result?.code) && Date.now() - began < RESUBMIT.max_ms) {
					row.state = "waiting"; row.message = ""; render_batch();
					await sleep(step);
					step = Math.min(RESUBMIT.max_step_ms, step * 2);
					if (!live) return;
					result = await submit();
				}
				if (!result?.accepted) {
					row.state = "failed";
					row.message = code_text(result?.code);
					return;
				}
				row.state = "recognizing"; render_batch();
				if (result.page_count) row.pages = result.page_count;
				batch = FINISHED.has(result.state) || BROKEN.has(result.state) ? result : await wait_batch(result.name,
					latest => {
						const reading = Boolean(latest.reading) && !row.reading;
						const paged = (Number(latest.pages_done) || 0) > (Number(row.pages_done) || 0);
						if (reading) row.reading = true;
						if (paged) row.pages_done = latest.pages_done;
						const checked = Number(latest.to_check) > 0
							&& (!row.to_check || (Number(latest.checked) || 0) > (Number(row.checked) || 0));
						if (checked) Object.assign(row, {checked: Number(latest.checked) || 0, to_check: Number(latest.to_check)});
						if (reading || paged || checked) paint_progress();
					});
			} catch (error) { globalThis.pearnlyCaught?.(error, "intake-upload");
				if (!error?._server_messages && !error?.responseJSON) console.error(error);
				row.state = "failed";
				row.message = failure(error, error?.status || "");
				return;
			}
			if (!batch) return;  // 页面已切走
			row.records = batch.history_records || [];
			row.state = batch.state === "saved" ? "recognized" : batch.state === "not_invoice" ? "not_invoice" : "failed";
			// 结果不明＝中途断了、服务端不会自己重跑（不重复付费调用），也没扣费：直说重新上传，不叫人「稍后刷新」
			// （2026-09-28 复测：识别服务连接中断，15 页 PDF 整份停在这里）。
			row.message = batch.state === "uncertain" ? __("cowork.intake.interrupted") : code_text(batch.last_code);
		};

		const send = async row => {
			row.state = "uploading"; render_batch();
			try {
				// 站点开关打开时照片先在浏览器里缩到识别用得上的大小（`p.shrink_photo`，默认原样）。
				const file = await p.shrink_photo(row.file);
				// 开了直传时原件直接传到谷歌存储，否则照旧经服务器（`p.upload_original`，post-file.js）。
				const source = await p.upload_original(file, row.key, {alive: () => live});
				if (source) {
					row.source = source.name;
					row.pages = source.page_count;
					row.state = "uploaded";
				}
			} catch (error) { globalThis.pearnlyCaught?.(error, "intake-upload");
				row.state = "failed";
				// 断网等没有响应的失败（浏览器只给英文的「Failed to fetch」）说「网络错误」。
				row.message = error?.status !== undefined ? failure(error, error.status) : __("intake.error.poll_unreachable");
			}
			if (!live) return;
			render_batch();
		};

		/** 一批原件：先全部上传（最多 6 份同时，上传后才知道每份几页），再最多 6 份同时识别；
		 * 等候页上走「已识别 N/总 页 · 百分比」，全部有结论才收起。 */
		const run_batch = async waiting => {
			if (!waiting.length) return;
			progress.rows = waiting;
			paint_progress();
			const pool = async (items, job) => {
				const queue = items.slice();
				const worker = async () => {
					while (queue.length && live) await job(queue.shift());
				};
				await Promise.all(Array.from({length: Math.min(PARALLEL, queue.length)}, worker));
			};
			try {
				await pool(waiting, async row => {
					await send(row);
					if (row.state !== "uploaded") row.finished = true;
					paint_progress();
				});
				await pool(waiting.filter(row => row.state === "uploaded"), async row => {
					await recognize(row);
					row.finished = true;
					paint_progress();
				});
			} finally {
				end_progress();
			}
			if (!live) return;
			render_batch();
			// 收尾提示照旧线上：一张都没识别出来就说「识别结果为空」；有失败就报成功/失败各几份。
			const records = waiting.flatMap(row => row.records || []);
			const failed = waiting.filter(row => row.state === "failed").length;
			if (!records.length) {
				// 一张都没出来分两种（12-18 7-11 缺口四）：全部判为不是发票（重传没用）/ 其余（上传、提交或识别失败，各文件行上
				// 已有原因，弹窗不重复）
				const none_invoice = waiting.every(row => row.state === "not_invoice");
				frappe.msgprint({title: t("intake.title"), indicator: "red",
					message: p.escape(t(none_invoice ? EMPTY_TEXT.not_invoice : EMPTY_TEXT.failed))});
				return;
			}
			if (failed) frappe.show_alert({message: p.escape(t("intake.proc.batchFail", records.length, failed)),
				indicator: "orange"});
			// 这一批的票都摆进「发票」下拉。识别后的质量提示（如可能重复的张数）不在录入口显示（用户 2026-10-02）。
			await set_batch(records);
			// 识别出来的第一张直接回填到左边，接着就能复核。
			await open_record(records[0]);
		};

		file_input.on("change", async () => {
			const chosen = Array.from(file_input[0].files || []);
			file_input.val("");
			// 按选文件的顺序识别与编号（「发票 i/n」跟着这个顺序）；表格里新的一批摆在最上面。
			const added = chosen.map(file => ({file, name: file.name, size: file.size, key: uuid(),
				state: "new", message: "", source: "", records: []}));
			rows.unshift(...added);
			render_batch();
			await run_batch(added);
		});

		render_batch();
		if (name) {
			// 从列表点「复核」进来：这份原件识别出了几张票，就把同一份的都摆进「发票」下拉。
			const record = await detail(name);
			const siblings = record.source_file && Number(record.source_total) > 1
				? await p.intake_sibling_names(record.source_file) : [];
			await set_batch(siblings.includes(name) ? siblings : [name]);
			await open_record(name);
		}
		// 切走时收干净：预览框在 `window` 上挂过鼠标事件（见共用层 `document_viewer.destroy`）。
		const cleanup = () => {live = false; end_progress(); nav.destroy(); preview.destroy();};
		if (!still_current()) return cleanup;
		return cleanup;
	};
})();
