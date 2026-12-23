// 用 typescript 的语法树给出每个文件里不是代码的各段与每个 catch 的位置（`test_js_source.py` 拿它核 `scripts/js_source.py`）。
// 用法：node scripts/js-truth.cjs <装了 typescript 的目录>，标准输入是文件清单（JSON），输出 {文件: {catches, spans}}，位置按 UTF-16 数
const ts = require(process.argv[2] + "/node_modules/typescript");
const fs = require("fs");
const out = {};
for (const file of JSON.parse(fs.readFileSync(0, "utf8"))) {
	let text = fs.readFileSync(file, "utf8");
	let kind = file.endsWith(".tsx") ? ts.ScriptKind.TSX : file.endsWith(".ts") ? ts.ScriptKind.TS : ts.ScriptKind.JS;
	if (file.endsWith(".vue")) {
		const blank = (part) => part.replace(/[^\n]/g, " ");
		let kept = "", at = 0, open;
		const tag = /<script\b[^>]*>/gi;
		while ((open = tag.exec(text))) {
			const end = text.indexOf("</script", tag.lastIndex);
			kept += blank(text.slice(at, tag.lastIndex)) + text.slice(tag.lastIndex, end);
			tag.lastIndex = at = end;
		}
		text = kept + blank(text.slice(at));
		kind = ts.ScriptKind.TS;
	}
	const tree = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, kind);
	const catches = [], spans = [];
	const add = (start, end) => { if (end > start) spans.push([start, end]); };
	const walk = (node) => {
		if (ts.isCatchClause(node)) catches.push(node.getStart(tree));
		if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression) && node.expression.name.text === "catch") {
			catches.push(node.expression.name.getStart(tree));
		}
		const start = node.getStart(tree), end = node.end;
		if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node) || ts.isTemplateTail(node)) add(start + 1, end - 1);
		else if (ts.isTemplateHead(node) || ts.isTemplateMiddle(node)) add(start + 1, end - 2);
		else if (ts.isRegularExpressionLiteral(node)) add(start + 1, text.lastIndexOf("/", end - 1));
		else if (ts.isJsxText(node)) add(node.pos, node.end);
		node.forEachChild(walk);
	};
	walk(tree);
	out[file] = { catches, spans, errors: tree.parseDiagnostics.length };
}
process.stdout.write(JSON.stringify(out));
