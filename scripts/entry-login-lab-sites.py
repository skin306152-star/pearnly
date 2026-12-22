"""Sign-in mix-up lab, step 2: billing registry, the entry site and five tenant sites. Synthetic only."""
import json
import os

if os.environ.get("PEARNLY_ENTRY_LOGIN_LAB") != "1":
    raise SystemExit("Run through scripts/entry-login-lab.sh inside the lab bench only")

os.chdir("/home/frappe/frappe-bench/sites")
import frappe  # noqa: E402

facts = json.load(open("/tmp/entry-lab-facts.json"))
ROOT_TOKEN = "lab-billing-root-token"
# site → (tenant, product, 开户管理员); erptwo 一人管两家（erp2 与 dms），登录后要选一次
TENANTS = {"erp.lab": ("T-2026-0001", "erp", "erpone"), "erp2.lab": ("T-2026-0002", "erp", "erptwo"),
           "dms.lab": ("T-2026-0003", "dms", "erptwo"), "cowork.lab": ("T-2026-0004", "cowork", "cowone"),
           "cowork2.lab": ("T-2026-0005", "cowork", "cowtwo")}
EXTRA = {"erp.lab": ("linked",), "dms.lab": ("dmsone",)}


def issuer(site):
    return f"{facts['public']}/realms/{facts['sites'][site]}"


def configure(site, **values):
    path = f"{site}/site_config.json"
    data = json.load(open(path))
    data.update(values)
    json.dump(data, open(path, "w"), indent=1)


def run(site, fn):
    frappe.init(site=site, sites_path=".")
    frappe.connect()
    try:
        fn()
        frappe.db.commit()
        frappe.clear_cache()
    finally:
        frappe.destroy()


def billing():
    from pearnly_control.assistant_entry import registry

    for site, (tenant, product, owner) in TENANTS.items():
        if not frappe.db.exists("Pearnly Tenant", tenant):
            frappe.get_doc({"doctype": "Pearnly Tenant", "tenant_name": "Lab " + site, "status": "active"}).insert(
                ignore_permissions=True, set_name=tenant)
        registry.record(tenant, product, site, issuer(site), owner, owner + "@lab.test",
                        facts["subjects"][f"{facts['sites'][site]}:{owner}"])


def control_people():
    from frappe.utils.password import update_password

    for name in ("boss", "helper"):
        email = name + "@lab.test"
        if not frappe.db.exists("User", email):
            frappe.get_doc({"doctype": "User", "email": email, "first_name": name, "enabled": 1, "send_welcome_email": 0,
                            "user_type": "System User"}).insert(ignore_permissions=True)
        update_password(email, "lab-pw-1")


def entry():
    from pearnly_control.assistant_entry import contracts
    from frappe.installer import update_site_config

    for key, value in {"pearnly_assistant_entry": 1, "pearnly_assistant_entry_url": "https://cc.lab",
                       "pearnly_assistant_entry_billing_url": "https://billing.lab",
                       "pearnly_assistant_entry_billing_host": "billing.lab",
                       "pearnly_assistant_entry_token": contracts.entry_token(ROOT_TOKEN),
                       "pearnly_assistant_entry_default_issuer": issuer("erp.lab")}.items():
        update_site_config(key, value)
    frappe.db.set_single_value("Website Settings", "home_page", "ai")


def tenant(site, owner):
    def create():
        for name in (owner, *EXTRA.get(site, ())):
            email = name + "@lab.test"
            if not frappe.db.exists("User", email):
                frappe.get_doc({"doctype": "User", "email": email, "first_name": name, "enabled": 1,
                                "user_type": "System User", "send_welcome_email": 0,
                                "roles": [{"role": "System Manager"}]}).insert(ignore_permissions=True)
            subject = facts["subjects"][f"{facts['sites'][site]}:{name}"]
            frappe.db.delete("Pearnly Identity", {"user": email})
            frappe.get_doc({"doctype": "Pearnly Identity", "issuer": issuer(site), "subject": subject,
                            "user": email, "status": "active"}).insert(ignore_permissions=True)
        if site == "erp.lab" and not frappe.db.exists("Pearnly LINE Binding", {"line_user_id": facts["lines"]["lineone"]}):
            frappe.get_doc({"doctype": "Pearnly LINE Binding", "user": "linked@lab.test", "status": "active",
                            "line_user_id": facts["lines"]["lineone"]}).insert(ignore_permissions=True)
    return create


configure("billing.lab", pearnly_billing_only=1, pearnly_billing_scoped_tokens=1, pearnly_billing_token=ROOT_TOKEN,
          host_name="https://billing.lab")
run("billing.lab", billing)
run("control.lab", control_people)
run("cc.lab", entry)
for site, (tenant_id, product, owner) in TENANTS.items():
    configure(site, host_name=f"https://{site}", pearnly_product=product, pearnly_tenant=tenant_id,
              pearnly_oidc_issuer=issuer(site), pearnly_oidc_client_id=site, pearnly_oidc_client_secret=site + "-oidc",
              pearnly_oidc_redirect_uri=f"https://{site}/api/method/pearnly_core.identity.callback",
              pearnly_native_account=True, pearnly_assistant_entry_url="https://cc.lab",
              **({"pearnly_line_liff_id": "2010411313-labliff", "pearnly_line_login_idp": facts["alias"]}
                 if site == "erp.lab" else {}))
    run(site, tenant(site, owner))
print("sites ready:", ", ".join(TENANTS))
