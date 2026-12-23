"""Shared Odoo XML-RPC connection for the bookkeeping scripts.

The API key is never stored in the repo. It is read from the environment
variable ODOO_API_KEY, or from an env file outside the repo
(default: ~/.config/suits/<client>.env, override with ODOO_ENV_FILE).
The env file holds lines like ODOO_API_KEY=...
"""
import json
import os
import xmlrpc.client
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_rules(client):
    return json.loads((HERE / f"{client}_rules.json").read_text())


def _load_env_file(client):
    path = Path(os.environ.get("ODOO_ENV_FILE", Path.home() / ".config" / "suits" / f"{client}.env"))
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


class Odoo:
    def __init__(self, client, cfg):
        _load_env_file(client)
        o = cfg["odoo"]
        self.url = os.environ.get("ODOO_URL", o["url"]).rstrip("/")
        self.db = os.environ.get("ODOO_DB", o["db"])
        user = os.environ.get("ODOO_USERNAME", o["username"])
        self.key = os.environ.get("ODOO_API_KEY")
        if not self.key:
            raise SystemExit("ODOO_API_KEY missing: set it in the environment or in the env file.")
        common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common")
        self.uid = common.authenticate(self.db, user, self.key, {})
        if not self.uid:
            raise SystemExit("Odoo authentication failed")
        self.m = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object", allow_none=True)
        self._acc = {}

    def x(self, model, method, args, kw=None):
        return self.m.execute_kw(self.db, self.uid, self.key, model, method, args, kw or {})

    def acc(self, code):
        if code not in self._acc:
            r = self.x("account.account", "search", [[("code", "=", code)]])
            if not r:
                raise SystemExit(f"Account {code} not found")
            self._acc[code] = r[0]
        return self._acc[code]

    def partner(self, name):
        if not name:
            return None
        r = self.x("res.partner", "search", [[("name", "=ilike", name)]], {"limit": 1})
        return r[0] if r else None

    def lock_date(self):
        c = self.x("res.company", "search_read", [[]], {"fields": ["fiscalyear_lock_date", "hard_lock_date"], "limit": 1})[0]
        dates = [d for d in (c.get("fiscalyear_lock_date"), c.get("hard_lock_date")) if d]
        return max(dates) if dates else "0001-01-01"
