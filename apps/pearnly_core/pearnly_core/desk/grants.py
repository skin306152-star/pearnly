"""团队管理的授予判据：谁能把哪些授权发给别人（多产品共用；纯函数，不依赖框架与 IO）。

用户 12-15 定的层级：主账号（产品管理员）→ 管理员（勾了「团队管理」的人）→ 员工，层层下发：
- 主账号能发本租户可发的全部授权，包括「团队管理」本身；
- 管理员只能发**自己持有**的授权，发不了只留给主账号的那几项（「团队管理」），也摘不了；
- 授予者范围外的**存量**授权（例如以前发出去的）原样保留、只拦新增：编辑一个这样的员工时，表单里看不到的那部分
  照旧留在他身上，整张表单不会因为新规则存不了（主会话 12-15：已发出的不自动回收）。

**授权按维度表达**：一份授权是 ``{维度: 值的集合}``，例如
``{"roles": 功能角色, "companies": 公司, "connections": 连接, "branches": 分店, "warehouses": 仓库, ...}``。
每一维各自按同一条规则判（授予者持有的才能发），所以以后加维度（动作、数据范围、看全部）不改签名、不改调用方，
只多传一维。数据范围类的维度在原生 User Permission 里「没设 = 不限」，这类维度用 ``open_dims`` 声明：
授予者在这一维为空（不限）就视为持有这一维的全部可发值。

Frappe 原生没有「只能发自己持有的」：能写 User / User Permission 的人可以发任意值（锁定版本 16.33.0 里
User 只有 System Manager 能写），所以这一条只能补在产品这一层；授权本身仍是原生的 Has Role / User Permission。
评估见 `docs/work/2026-12-15-cowork-own-records-评估.md` 第 4、14 节。
"""

from collections.abc import Iterable, Mapping

Grant = Mapping[str, Iterable[str]]


def _values(mapping: Grant | None, dim: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(value).strip() for value in ((mapping or {}).get(dim) or ())))


def grantable(assignable: Grant, held: Grant, *, owner: bool, reserved: Grant | None = None,
              open_dims: Iterable[str] = ()) -> dict[str, tuple[str, ...]]:
    """授予者在每一维能发的值，按 ``assignable`` 里的顺序。

    ``assignable``：本租户每一维可发的值（买了、站点上真有）；``held``：授予者本人每一维持有的；
    ``owner``：是不是主账号（产品管理员 / 平台账号）；``reserved``：每一维只有主账号能发的值（如「团队管理」角色）；
    ``open_dims``：「为空即不限」的维度。"""
    open_dims = set(open_dims)
    result = {}
    for dim in assignable:
        values = _values(assignable, dim)
        if owner:
            result[dim] = values
            continue
        mine, keep_out = set(_values(held, dim)), set(_values(reserved, dim))
        unlimited = dim in open_dims and not mine
        result[dim] = tuple(value for value in values if (unlimited or value in mine) and value not in keep_out)
    return result


def merge(wanted: Grant, existing: Grant, allowed: Grant) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """按授予者范围合并一次保存：返回 ``(保存后每一维的值, 每一维被拒的值)``，只含 ``wanted`` 里给了的维度。

    ``wanted``：表单提交的；``existing``：对方现在持有、可能留下的；``allowed``：授予者能发的（:func:`grantable`）。
    范围内的按表单为准（勾上就有、去掉就摘）；范围外的存量原样保留（不管表单里有没有）；
    范围外又不是存量的就是新增越权，列进被拒，调用方据此整次拒绝。"""
    result, refused = {}, {}
    for dim in wanted:
        ok, have = set(_values(allowed, dim)), set(_values(existing, dim))
        asked = _values(wanted, dim)
        kept = sorted(have - ok)
        result[dim] = kept + [value for value in asked if value in ok and value not in kept]
        refused[dim] = [value for value in asked if value not in ok and value not in have]
    return result, refused


def manages(target: Grant, allowed: Grant, *, owner: bool, target_owner: bool = False,
            reserved: Grant | None = None, open_dims: Iterable[str] = ()) -> bool:
    """授予者能不能管这个人（停用、重置密码、改姓名、改授权都按这一条，主会话 12-15 第 12 节第 3 条）。

    ``target``：对方现在每一维持有的（只含本租户可发的值与只留给主账号的值，平台角色等不在其内）；
    ``allowed``：授予者能发的（:func:`grantable`）；``target_owner``：对方是不是主账号。
    - 主账号谁都管不了（产品里没有转让、不能互管）；授予者是主账号就能管其余所有人；
    - 对方持有只留给主账号发的值（例如别的管理员的「团队管理」）就管不了：管理员之间不能互相停用 / 重置 / 改动；
    - 其余每一维，对方的值都要全落在授予者能发的范围内；「为空即不限」的维度里对方为空（不限）也管不了，
      因为那等于比任何受限的授予者都宽，以后新增的值也会自动归他。"""
    if target_owner:
        return False
    if owner:
        return True
    open_dims = set(open_dims)
    for dim in set(target) | set(reserved or {}):
        if set(_values(target, dim)) & set(_values(reserved, dim)):
            return False
    for dim in allowed:
        values = set(_values(target, dim))
        if dim in open_dims and not values:
            return False
        if not values.issubset(set(_values(allowed, dim))):
            return False
    return True
