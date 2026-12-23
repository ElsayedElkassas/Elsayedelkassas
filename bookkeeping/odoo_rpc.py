"""Small XML-RPC helper. The API key is never stored in the repo.

Key lookup order: env ODOO_API_KEY, then the file in env ODOO_KEY_FILE,
then ~/.config/suits/<db>.key
"""
import os, ssl, xmlrpc.client, json, pathlib

def load_rules(path):
    return json.load(open(path, encoding="utf-8"))

def connect(cfg):
    o = cfg["odoo"]
    key = os.environ.get("ODOO_API_KEY")
    if not key:
        f = os.environ.get("ODOO_KEY_FILE") or str(pathlib.Path.home() / ".config/suits" / (o["db"] + ".key"))
        if os.path.exists(f):
            key = open(f).read().strip()
    if not key:
        raise SystemExit("No Odoo API key. Set ODOO_API_KEY or ODOO_KEY_FILE.")
    ca = "/root/.ccr/ca-bundle.crt"
    ctx = ssl.create_default_context(cafile=ca) if os.path.exists(ca) else ssl.create_default_context()
    m = xmlrpc.client.ServerProxy(o["url"] + "/xmlrpc/2/object", context=ctx, allow_none=True)
    db, uid = o["db"], o["uid"]
    def x(model, meth, *a, **k):
        return m.execute_kw(db, uid, key, model, meth, list(a), k)
    return x
