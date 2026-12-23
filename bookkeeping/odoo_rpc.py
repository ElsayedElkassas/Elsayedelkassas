"""Small XML-RPC helper shared by the bookkeeping scripts.

The API key is never stored in the repo. It is read from the environment
variable ODOO_API_KEY or from a key file outside the repo
(default ~/.config/odoo/<client>.key, override with ODOO_KEY_FILE).
"""
import json
import os
import ssl
import xmlrpc.client
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_rules(client):
    return json.loads((HERE / f"{client}_rules.json").read_text())


def _api_key(client):
    key = os.environ.get("ODOO_API_KEY")
    if key:
        return key.strip()
    path = Path(os.environ.get("ODOO_KEY_FILE", Path.home() / ".config" / "odoo" / f"{client}.key"))
    if not path.exists():
        raise SystemExit(f"No API key: set ODOO_API_KEY or create {path}")
    return path.read_text().strip()


class Odoo:
    def __init__(self, client, rules):
        cfg = rules["odoo"]
        cafile = os.environ.get("ODOO_CA_FILE") or ("/root/.ccr/ca-bundle.crt" if Path("/root/.ccr/ca-bundle.crt").exists() else None)
        ctx = ssl.create_default_context(cafile=cafile)
        self.db, self.uid, self.key = cfg["db"], cfg["uid"], _api_key(client)
        self.m = xmlrpc.client.ServerProxy(cfg["url"].rstrip("/") + "/xmlrpc/2/object", context=ctx, allow_none=True)

    def __call__(self, model, method, *args, **kw):
        try:
            return self.m.execute_kw(self.db, self.uid, self.key, model, method, list(args), kw)
        except xmlrpc.client.Fault as e:
            # Some methods (reconcile, button_draft) return None, which XML-RPC cannot marshal.
            if "cannot marshal None" in str(e):
                return None
            raise

    def account_id(self, code):
        ids = self("account.account", "search", [["code", "=", code]])
        if not ids:
            raise SystemExit(f"Account {code} not found")
        return ids[0]
