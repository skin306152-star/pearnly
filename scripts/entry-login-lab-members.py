"""Sign-in lab, member names: one username / email across tenants and products, against the real sites and Keycloak.

Runs inside the lab bench after `setup` and `serve` (scripts/entry-login-lab.sh members). Drives the same transport the
team pages use (pearnly_core.account.member_client on the tenant site → billing's member service → Keycloak), binds each
created employee on its own site like the team pages do. The people it leaves are the ones the G and H scenarios of
entry-login-lab-verify.py sign in: `twin` (two people, two passwords) and `duo` (one person with the same password in both).
"""
import json
import os
import runpy
import sys

if os.environ.get("PEARNLY_ENTRY_LOGIN_LAB") != "1":
    raise SystemExit("Run through scripts/entry-login-lab.sh inside the lab bench only")

os.chdir("/home/frappe/frappe-bench/sites")
import frappe  # noqa: E402

facts = json.load(open("/tmp/entry-lab-facts.json"))
ROOT_TOKEN, PASSWORD = "lab-billing-root-token", "lab-pw-1"  # scan: fake
TENANT_OF = {"erp.lab": "T-2026-0001", "erp2.lab": "T-2026-0002", "cowork.lab": "T-2026-0004",
             "cowork2.lab": "T-2026-0005"}


def setup():
    """Billing gets the production member clients of both pools; the tenant sites get their billing credential."""
    sys.path.insert(0, "/lab/infrastructure/production")
    production = runpy.run_path("/lab/infrastructure/production/configure-member-identity.py")
    values, configure = {}, runpy.run_path("/lab/scripts/entry-login-lab-sites.py", run_name="lab")["configure"]
    for realm, prefix in (("pearnly-business", "pearnly_member_identity_"),
                          ("pearnly-cowork", "pearnly_member_identity_cowork_")):
        api = production["Keycloak"]("http://keycloak:8080", realm, "lab-admin", "lab-admin-only")
        for key, value in production["configure"](api, values).items():
            values.setdefault(key.replace("pearnly_member_identity_", prefix), value)
    configure("billing.lab", **values)
    from pearnly_control.billing_auth import tenant_token

    for site, tenant in TENANT_OF.items():
        product = "cowork" if site.startswith("cowork") else "erp"
        configure(site, pearnly_billing_api="https://billing.lab", pearnly_billing_host_header="billing.lab",
                  pearnly_billing_token=tenant_token(ROOT_TOKEN, tenant, product))


def on(site, fn, *args):
    frappe.init(site=site, sites_path=".")
    frappe.connect()
    try:
        frappe.local.lang = "zh"
        result = fn(*args)
        frappe.db.commit()
        return result
    finally:
        frappe.destroy()


def add(site, username, email, password=PASSWORD):
    """What「添加用户」does for the identity half: returns the subject, or the message the administrator sees."""
    def create():
        from pearnly_core.account import member_client

        try:
            return member_client.create(email, username, password), ""
        except Exception as error:
            return "", str(error)
    return on(site, create)


def employ(site, username, email, password=PASSWORD):
    """「添加用户」整件事：身份服务建号，再在本站建账号并绑定。"""
    subject, refusal = add(site, username, email, password)

    def bind():
        issuer = frappe.conf.pearnly_oidc_issuer
        if not frappe.db.exists("User", email):
            frappe.get_doc({"doctype": "User", "email": email, "username": username, "first_name": username, "enabled": 1,
                            "user_type": "System User", "send_welcome_email": 0,
                            "roles": [{"role": "System Manager"}]}).insert(ignore_permissions=True)
        if not frappe.db.exists("Pearnly Identity", {"issuer": issuer, "subject": subject}):
            frappe.get_doc({"doctype": "Pearnly Identity", "issuer": issuer, "subject": subject, "user": email,
                            "status": "active"}).insert(ignore_permissions=True)
    if subject:
        on(site, bind)
    return subject, refusal


def registry():
    return [dict(row) for row in frappe.get_all("Pearnly Member Identity", fields=["tenant", "username", "subject", "realm"])]


def indexes():
    found = {}
    for row in frappe.db.sql("show index from `tabPearnly Member Identity`", as_dict=True):
        found.setdefault((row.Key_name, not row.Non_unique), []).append(row.Column_name)
    return {tuple(columns) for (_name, unique), columns in found.items() if unique}


def expect(got, want, what):
    if got != want:
        raise SystemExit(f"FAIL {what}: 应为 {want!r}，实际 {got!r}")
    print("ok  ", what)


def check():
    expect(on("billing.lab", indexes), {("name",), ("subject",), ("realm", "username"), ("realm", "email")}, "登记表的唯一约束")
    expect([row for row in on("billing.lab", registry) if not row["realm"]], [], "每行都记着账号池")
    a, refused = employ("erp.lab", "twin", "twin.erp@lab.test", "erp-pw")  # scan: fake
    b, refused_too = employ("cowork2.lab", "twin", "twin.cow@lab.test", "cow-pw")  # scan: fake
    expect((bool(a), bool(b), a != b, refused, refused_too), (True, True, True, "", ""), "不同产品、不同租户：同一个用户名都建成，是两个人")
    c, _ = employ("erp.lab", "samemail1", "same.mail@lab.test")
    d, _ = employ("cowork.lab", "samemail2", "same.mail@lab.test")
    expect(bool(c and d and c != d), True, "不同产品：同一个邮箱都建成")
    e, _ = employ("cowork2.lab", "twin", "twin.cow@lab.test", "cow-pw")  # scan: fake
    expect(e, b, "同一请求重发还是同一个人")
    before = len(on("billing.lab", registry))
    expect(add("erp2.lab", "Twin", "twin.erp2@lab.test")[1] != "", True, "同产品、不同租户：同名仍拒绝")
    message = add("erp2.lab", "erpone", "retry@lab.test")[1]
    expect("erpone" in message, True, f"撞别家管理员：说出是哪个用户名（{message}）")
    expect(len(on("billing.lab", registry)), before, "被拒的都没留下登记")
    expect(add("erp2.lab", "retryone", "retry@lab.test")[1], "", "同一个邮箱换个用户名马上能建")
    expect([employ("erp2.lab", "duo", "duo.erp@lab.test")[1], employ("cowork.lab", "duo", "duo.cow@lab.test")[1]], ["", ""],
           "同一个人两个产品各一个号、密码一样")


if __name__ == "__main__":
    setup()
    check()
    print("members ready")
