"""团队管理的层级判据挂到原生保存上（多产品共用）：主账号 → 管理员 → 员工，谁能发什么、能管谁。

判据本身是纯函数 :mod:`pearnly_core.desk.grants`；本模块只取数并在原生 ``User.validate`` 与
``User Permission`` 的 ``validate`` / ``on_trash`` 上执行，于是不经团队页、直接改账号也受同一规则约束
（评估 `docs/work/2026-12-15-cowork-own-records-评估.md` 第 4 节、第 14 节第 2 步）。团队页服务先调同一套函数，
给出对话框里能勾什么、名单里显示谁。

产品在自己的 ``hooks.py`` 声明 ``pearnly_team_policy = ["<点路径>"]``（ADR-009：产品自己声明），无参函数，
不是本产品站点时回 ``None``，否则回一个字典：

- ``owner_roles``：主账号（产品管理员 / 平台管理员）的角色；
- ``manager_roles``：能管团队的非主账号角色（ERP 的「团队管理」）；
- ``member_roles``：本产品员工身上可能有的全部授权角色（含功能被关掉的），判「改了哪些授权」只看这些；
- ``assignable``：``{维度: 本租户可发的值}``；``reserved``：``{维度: 只有主账号能发的值}``；
- ``open_dims``：「为空即不限」的维度（原生 User Permission 没设 = 不限）；
- ``dimensions``：``{User Permission 的 allow 表: 维度}``，例如 ``{"ERP Company": "companies"}``；
- ``held``：``held(user) -> {维度: 值}``，一个账号现在持有的（角色、各维 User Permission）。

没声明的产品（DMS）不受本模块影响，原有两条硬规则（`desk.permissions.guard_user_roles`）照旧。
"""

from dataclasses import dataclass

import frappe
from frappe import _

from pearnly_core.desk import grants

HOOK = "pearnly_team_policy"
NOT_PERMITTED = "Not permitted"
_SKIP_ACTORS = ("Administrator", "Guest")


@dataclass(frozen=True)
class Scope:
    spec: dict
    user: str
    owner: bool
    manager: bool
    allowed: dict


def declaration() -> dict | None:
    for path in frappe.get_hooks(HOOK) or []:
        spec = frappe.get_attr(path)()
        if spec:
            return spec
    return None


def scope(user: str | None = None, spec: dict | None = None) -> Scope | None:
    """授予者的范围：是不是主账号、是不是管理员、每一维能发什么。本站点没有声明时回 ``None``。"""
    spec = spec or declaration()
    if not spec:
        return None
    user = user or frappe.session.user
    held = spec["held"](user) if user != "Administrator" else {}
    roles = set(held.get("roles") or ())
    owner = user == "Administrator" or bool(roles & set(spec["owner_roles"]))
    allowed = grants.grantable(spec["assignable"], held, owner=owner, reserved=spec.get("reserved"),
                               open_dims=spec.get("open_dims", ()))
    return Scope(spec=spec, user=user, owner=owner,
                 manager=owner or bool(roles & set(spec.get("manager_roles") or ())), allowed=allowed)


def target_grants(sc: Scope, held: dict) -> dict:
    """对方持有的、参与「能不能管」的部分：只看本租户可发的值与只留给主账号的值（Desk User、平台角色不算）。「为空即不限」的维度
    （公司）看全部：停用的公司也算授权，丢掉会让管理员管到带着范围外公司的人（公司重新启用后就看得到）。"""
    reserved = sc.spec.get("reserved") or {}
    whole = set(sc.spec.get("open_dims", ()))
    result = {}
    for dim in set(sc.spec["assignable"]) | set(reserved):
        universe = set(sc.spec["assignable"].get(dim) or ()) | set(reserved.get(dim) or ())
        result[dim] = [value for value in (held.get(dim) or ()) if dim in whole or value in universe]
    return result


def manages(sc: Scope, name: str, held: dict, *, relax: tuple = ()) -> bool:
    """``sc`` 的授予者能不能管 ``name``（``held`` 是对方现在持有的）。``relax`` 里的维度不要求「不限即管不了」
    （写 User Permission 的中途，对方这一维可能暂时为空）。"""
    if name in _SKIP_ACTORS or not sc.manager:
        return False
    target_owner = bool(set(held.get("roles") or ()) & set(sc.spec["owner_roles"]))
    return grants.manages(target_grants(sc, held), sc.allowed, owner=sc.owner, target_owner=target_owner,
                          reserved=sc.spec.get("reserved"),
                          open_dims=set(sc.spec.get("open_dims", ())) - set(relax))


def _deny():
    frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)


def _judged_actor() -> Scope | None:
    """要判的保存：产品站点、不是安装 / 迁移、操作人是本产品的非主账号。主账号与平台账号（开户、迁移、补丁）不判。"""
    flags = frappe.flags
    if not frappe.conf.get("pearnly_product") or flags.in_install or flags.in_migrate or flags.in_patch:
        return None
    actor = frappe.session.user
    if actor in _SKIP_ACTORS:
        return None
    sc = scope(actor)
    return None if not sc or sc.owner else sc


def check_user(doc) -> None:
    """``User.validate``：非主账号改别人的账号（新建、停用、改姓名、改角色）都按同一判据。本人保存自己的个人页
    由 `desk.permissions.guard_user_roles` 管（角色原样还原），这里不判。"""
    if doc.name in _SKIP_ACTORS or doc.name == frappe.session.user:
        return
    sc = _judged_actor()
    if not sc:
        return
    if not sc.manager:
        _deny()
    spec = sc.spec
    before = None if doc.is_new() else doc.get_doc_before_save()
    held_before = {row.role for row in (before.roles if before else [])}
    if before is not None and not manages(sc, doc.name, {**spec["held"](doc.name), "roles": held_before}):
        _deny()
    watched = set(spec["member_roles"]) | set(spec["owner_roles"]) | set((spec.get("reserved") or {}).get("roles") or ())
    after = {row.role for row in doc.roles}
    _merged, refused = grants.merge({"roles": sorted(after & watched)}, {"roles": held_before & watched},
                                    {"roles": sc.allowed.get("roles") or ()})
    if refused["roles"]:
        _deny()


def check_user_permission(doc, method=None) -> None:
    """``User Permission`` 的 ``validate`` / ``on_trash``：非主账号只能给自己能管的人写自己范围内的值；
    自己的范围不能自己改（删掉自己的一条等于放宽自己）。没声明的 allow 表一律不许非主账号写。"""
    sc = _judged_actor()
    if not sc:
        return
    dim = (sc.spec.get("dimensions") or {}).get(doc.allow)
    if not sc.manager or not dim or doc.user == sc.user:
        _deny()
    held = sc.spec["held"](doc.user)
    if not manages(sc, doc.user, held, relax=(dim,)):
        _deny()
    if method == "on_trash":
        # 删掉最后一条 = 这一维变成不限，比授予者宽：非主账号不许（团队页先补新的再删旧的，不会走到这里）
        rest = list(held.get(dim) or ())
        if doc.for_value in rest:
            rest.remove(doc.for_value)
        if dim in set(sc.spec.get("open_dims", ())) and not rest:
            _deny()
    elif doc.for_value not in set(sc.allowed.get(dim) or ()):
        _deny()
