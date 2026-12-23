"""Small JSON-RPC helper for the bookkeeping scripts.

Credentials come from environment variables, never from the repo:

    ODOO_URL       e.g. https://sfuk-027-coutiful.odoo.com
    ODOO_DB        e.g. sfuk-027-coutiful
    ODOO_USERNAME  login used for the API key
    ODOO_API_KEY   RPC-scoped API key
    ODOO_CA_BUNDLE optional CA bundle path (for a proxy)

JSON-RPC is used instead of XML-RPC because Odoo methods that return
None (reconcile, action_post, ...) break the XML-RPC marshaller.
"""
import json
import os
import ssl
import urllib.request


class Odoo:
    def __init__(self):
        self.url = os.environ["ODOO_URL"].rstrip("/")
        self.db = os.environ["ODOO_DB"]
        self.username = os.environ["ODOO_USERNAME"]
        self.key = os.environ["ODOO_API_KEY"]
        cafile = os.environ.get("ODOO_CA_BUNDLE")
        self.ctx = ssl.create_default_context(cafile=cafile) if cafile else ssl.create_default_context()
        self.uid = self._call("common", "authenticate", [self.db, self.username, self.key, {}])
        if not self.uid:
            raise RuntimeError("Authentication failed: check ODOO_DB/ODOO_USERNAME/ODOO_API_KEY")

    def _call(self, service, method, args):
        payload = {"jsonrpc": "2.0", "method": "call",
                   "params": {"service": service, "method": method, "args": args}}
        req = urllib.request.Request(self.url + "/jsonrpc", json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, context=self.ctx, timeout=120) as resp:
            data = json.load(resp)
        if data.get("error"):
            err = data["error"].get("data", {}).get("message") or data["error"].get("message")
            raise RuntimeError(f"Odoo error in {method}: {err}")
        return data.get("result")

    def x(self, model, method, *args, **kwargs):
        return self._call("object", "execute_kw", [self.db, self.uid, self.key, model, method, list(args), kwargs])

    def account_id(self, code):
        res = self.x("account.account", "search_read", [("code", "=", code)], fields=["id"])
        if not res:
            raise RuntimeError(f"Account {code} not found")
        return res[0]["id"]
