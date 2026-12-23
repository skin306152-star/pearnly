"""流程用例：页头筛选的下拉点开后整张看得见，不被下面的内容盖住（用户 12-23：ERP 任务管理的看板下拉被页签挡住；三个产品共用一条样式，
`pearnly_core/public/desk/product.css` 的 `.page-form .awesomplete > ul`）。

逐个打开本产品菜单里的全部页面，另加任务管理的几个视图、盘点详情（手机上物料名称那列默认冻结，表头会压住下拉）；页头有筛选下拉的，
每个都点开，在列表范围内按格子取点，用浏览器自己的命中测试（`elementFromPoint`）看压在最上面的是不是列表自己。只点开、不选，不写数据。
"""
from __future__ import annotations

import json

from desk_page_menu import pages, product_of

TITLE = "页头筛选的下拉点开后不被下面的页签、表头盖住：全部页面逐个点开 × 电脑与手机"
# 每个产品里一定有页头筛选下拉的页面（少了说明没点到，不能算过）
EXPECTED = {"erp": ["pearnly-home", "pearnly-inventory", "pearnly-tasks", "pearnly-stock-count"],
            "cowork": ["pearnly-home", "pearnly-intake", "pearnly-work", "pearnly-stocktake"],
            "dms": ["pearnly-records"]}
BOARDS = {"erp": "pearnly-tasks", "cowork": "pearnly-work"}

LIB = r"""
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await sleep(250);q=($.active===0)?q+1:0;}};
const seen=e=>Boolean(e&&e.getClientRects().length);
const inputs=()=>[...([...document.querySelectorAll('.page-container')].find(seen)?.querySelectorAll('.page-form .awesomplete input')||[])].filter(seen);
const probe=input=>{const list=input.closest('.awesomplete').querySelector('[role=listbox]'); const field=input.dataset.fieldname;
  if(!seen(list)) return {field, open:false};
  const r=list.getBoundingClientRect(); let points=0, covered=0; const by=new Set();
  for(let i=1;i<8;i++) for(let y=r.top+3;y<Math.min(r.bottom,innerHeight)-2;y+=6){const x=r.left+r.width*i/8; if(x<0||x>=innerWidth) continue;
    points++; const hit=document.elementFromPoint(x,y); if(!list.contains(hit)){covered++; by.add(String(hit?.className?.baseVal??hit?.className).slice(0,40));}}
  return {field, open:true, options:list.children.length, points, covered, by:[...by]};};
"""


def prepare(lab, manifest):
    product = product_of(manifest)
    routes = [[page] for page in pages(product)]
    if product in BOARDS:
        routes += [[BOARDS[product], "view", view] for view in ("mine", "calendar", "table")]
    if product == "erp":
        counts = lab.python(manifest["site"], """
print(json.dumps(frappe.get_all("ERP Stock Count", pluck="name", order_by="creation desc", limit_page_length=1)))
""")
        routes += [["pearnly-stock-count", name] for name in counts]
    if product == "cowork":
        routes += [["pearnly-stocktake", row["name"]] for row in manifest["stock_counts"][:1]]
    return {"product": product, "routes": routes}


def steps(params, camera_code=None):
    return [{"name": "/".join(route), "js": LIB + f"""
frappe.set_route({json.dumps(route)}); await sleep(600); await idle();
if({json.dumps(len(route) > 1)}) for(let k=0;k<60&&!inputs().length;k++) await sleep(250);
await sleep(500);
const lists=[]; for(const input of inputs()){{input.focus(); input.click(); await sleep(400); lists.push(probe(input)); input.blur(); await sleep(250);}}
return {{lists}};"""} for route in params["routes"]]


def judge(params, results, camera_code=None):
    seen = {row["step"]: (row.get("value") or {}).get("lists") for row in results if row.get("step")}
    names = ["/".join(route) for route in params["routes"]]
    cases = [{"case": "every page was opened", "missing": [name for name in names if seen.get(name) is None],
              "ok": all(seen.get(name) is not None for name in names)}]
    found = {name.split("/")[0] for name in names if seen.get(name)}
    cases.append({"case": "the pages known to have a head filter list were checked", "found": sorted(found),
                  "ok": set(EXPECTED[params["product"]]) <= found})
    for name in names:
        for row in seen.get(name) or []:
            cases.append({"case": f"{name}: the {row['field']} list opens and nothing covers it", "seen": row,
                          "ok": bool(row["open"] and row["options"] and row["points"] and not row["covered"])})
    return cases


def verify(lab, manifest, params, camera_code=None):
    return []
