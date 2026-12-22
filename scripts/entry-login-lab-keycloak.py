"""Sign-in mix-up lab, step 1: both account pools with the production settings, synthetic people, a fake LINE.

Writes /tmp/entry-lab-facts.json inside the lab bench. Uses the production scripts' own representations, so the lab
Keycloak differs from production only in names and secrets.
"""
import json
import os
import runpy
import sys

if os.environ.get("PEARNLY_ENTRY_LOGIN_LAB") != "1":
    raise SystemExit("Run through scripts/entry-login-lab.sh inside the lab bench only")

PRODUCTION = "/lab/infrastructure/production"
sys.path.insert(0, PRODUCTION)
line = runpy.run_path("/lab/scripts/production/configure-line-login.py")
settings = runpy.run_path(PRODUCTION + "/bootstrap-auth.py")["realm_settings"]
configure_entry = runpy.run_path(PRODUCTION + "/configure-ai-entry.py")["configure"]
KC, PUBLIC, PASSWORD = "http://keycloak:8080", "https://auth.lab", "lab-pw-1"  # scan: fake
BUSINESS, COWORK = "pearnly-business", "pearnly-cowork"
ALIAS, CHANNEL = "line-2010411313", "2010411313"
SITES = {"erp.lab": BUSINESS, "erp2.lab": BUSINESS, "dms.lab": BUSINESS, "cowork.lab": COWORK, "cowork2.lab": COWORK}
PEOPLE = {BUSINESS: ("erpone", "erptwo", "dmsone", "linked", "nobody", "both"),
          COWORK: ("cowone", "cowtwo", "both")}
LINES = {"lineone": "U" + "1" * 32, "linetwo": "U" + "2" * 32}

root = line["Keycloak"](KC, "master", "lab-admin", "lab-admin-only")
for realm in (BUSINESS, COWORK, "fakeline"):
    if root.exists(f"/admin/realms/{realm}"):
        root.request(f"/admin/realms/{realm}", "DELETE")


def relax(realm, unmanaged=False):
    profile = root.request(f"/admin/realms/{realm}/users/profile")
    if unmanaged:
        profile["unmanagedAttributePolicy"] = "ENABLED"
    for attribute in profile["attributes"]:
        if attribute["name"] in ("firstName", "lastName") or (unmanaged and attribute["name"] == "email"):
            attribute.pop("required", None)
    root.request(f"/admin/realms/{realm}/users/profile", "PUT", profile)


def person(realm, username, **more):
    root.request(f"/admin/realms/{realm}/users", "POST", {
        "username": username, "enabled": True, "emailVerified": True,
        "credentials": [{"type": "password", "value": PASSWORD, "temporary": False}], **more})
    return root.request(f"/admin/realms/{realm}/users?username={username}&exact=true")[0]["id"]


root.request("/admin/realms", "POST", {"realm": "fakeline", "enabled": True})
relax("fakeline", unmanaged=True)
root.request("/admin/realms/fakeline/clients", "POST", {
    "clientId": CHANNEL, "secret": "fake-line-login-secret", "publicClient": False,
    "redirectUris": [f"{PUBLIC}/realms/{realm}/broker/{ALIAS}/endpoint" for realm in (BUSINESS, COWORK)],
    "protocolMappers": [{"name": "line-sub", "protocol": "openid-connect",
                         "protocolMapper": "oidc-usermodel-attribute-mapper",
                         "config": {"user.attribute": "line_id", "claim.name": "sub", "jsonType.label": "String",
                                    "id.token.claim": "true", "access.token.claim": "true",
                                    "userinfo.token.claim": "true"}}]})
for name, line_id in LINES.items():
    person("fakeline", name, attributes={"line_id": [line_id]})

subjects = {}
for realm in (BUSINESS, COWORK):
    root.request("/admin/realms", "POST", settings(realm))
    relax(realm)
    api = line["Keycloak"](KC, realm, "lab-admin", "lab-admin-only")
    configure_entry(api, ["https://cc.lab"])
    for site, pool in SITES.items():
        if pool != realm:
            continue
        base = f"https://{site}"
        root.request(f"/admin/realms/{realm}/clients", "POST", {
            "clientId": site, "secret": site + "-oidc", "publicClient": False, "standardFlowEnabled": True,
            "directAccessGrantsEnabled": False,
            "redirectUris": [base + "/api/method/pearnly_core.identity.callback"], "webOrigins": [base],
            "attributes": {"pkce.code.challenge.method": "S256",
                           "post.logout.redirect.uris": base + "/##https://cc.lab/*",
                           "backchannel.logout.url": base + "/api/method/pearnly_core.identity.backchannel_logout",
                           "backchannel.logout.session.required": "true"}})
    line["configure_realm"](api)
    line["configure_site"](api, alias=ALIAS, login_channel_id=CHANNEL, login_channel_secret="fake-line-login-secret",
                           endpoints={"authorizationUrl": f"{PUBLIC}/realms/fakeline/protocol/openid-connect/auth",
                                      "tokenUrl": f"{PUBLIC}/realms/fakeline/protocol/openid-connect/token",
                                      "userInfoUrl": f"{PUBLIC}/realms/fakeline/protocol/openid-connect/userinfo",
                                      "issuer": ""})
    for username in PEOPLE[realm]:
        subjects[f"{realm}:{username}"] = person(realm, username, email=f"{username}@lab.test")
    # The person Keycloak keeps for one LINE (made by the control plane in production, no password).
    if realm == BUSINESS:
        root.request(f"/admin/realms/{realm}/users", "POST", {
            "username": "pearnly-line-lab", "email": "line-lab@line.invalid", "enabled": True, "emailVerified": True})
        holder = root.request(f"/admin/realms/{realm}/users?username=pearnly-line-lab&exact=true")[0]["id"]
        root.request(f"/admin/realms/{realm}/users/{holder}/federated-identity/{ALIAS}", "POST", {
            "identityProvider": ALIAS, "userId": LINES["lineone"], "userName": LINES["lineone"]})
json.dump({"subjects": subjects, "sites": SITES, "alias": ALIAS, "lines": LINES, "public": PUBLIC},
          open("/tmp/entry-lab-facts.json", "w"))
print("keycloak ready:", ", ".join(sorted(subjects)))
