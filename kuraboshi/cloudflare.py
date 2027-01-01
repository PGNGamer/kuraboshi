"""The way in for public websites: a Cloudflare Tunnel.

The server calls out to Cloudflare, and Cloudflare passes visitors back along
that line. So no port is opened on the router, and visitors never see the
address of your home. This sets it up with a token from your own account.
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .core import Problem

API = "https://api.cloudflare.com/client/v4"
HOST = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")


class Cloudflare:
    def __init__(self, token):
        self.token = token

    def ask(self, method, path, body=None):
        request = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json", "User-Agent": "Kuraboshi"})
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                out = json.loads(answer.read(5_000_000))
        except urllib.error.HTTPError as exc:
            try:
                said = [str(e.get("message", "")) for e in json.loads(exc.read(100_000)).get("errors") or []]
            except ValueError:
                said = []
            if exc.code in (400, 401, 403) and not path.startswith("/zones/") and method == "GET":
                raise Problem("Cloudflare didn't accept the token. Check that it has all three permissions.", 502)
            raise Problem("Cloudflare said no: " + ("; ".join(said)[:300] or f"error {exc.code}") + ("." if not said else ""), 404 if exc.code == 404 else 502)
        except (OSError, ValueError):
            raise Problem("Cloudflare couldn't be reached. Try again in a minute.", 502)
        if not out.get("success", True):
            raise Problem("Cloudflare said no: " + "; ".join(str(e.get("message")) for e in out.get("errors") or [])[:300], 502)
        return out.get("result")

    def domains(self):
        """Your domains there: name, its number, and whose account it is in."""
        return [{"name": z["name"], "id": z["id"], "account": z["account"]["id"], "ready": z.get("status") == "active"}
                for z in self.ask("GET", "/zones?per_page=50") or []]

    def make_tunnel(self, account, name):
        made = self.ask("POST", f"/accounts/{account}/cfd_tunnel", {"name": name, "config_src": "cloudflare"})
        token = made.get("token") or self.ask("GET", f"/accounts/{account}/cfd_tunnel/{made['id']}/token")
        return made["id"], token

    def state(self, account, tunnel):
        return self.ask("GET", f"/accounts/{account}/cfd_tunnel/{tunnel}").get("status")

    def drop_tunnel(self, account, tunnel):
        self.ask("DELETE", f"/accounts/{account}/cfd_tunnel/{tunnel}/connections")
        self.ask("DELETE", f"/accounts/{account}/cfd_tunnel/{tunnel}")

    def routes(self, account, tunnel, sites):
        """Which name leads to which website: {name: (its name here, port)}. Anything else gets a 404."""
        rules = [{"hostname": host, "service": f"http://{where}:{port}", "originRequest": {}} for host, (where, port) in sorted(sites.items())]
        self.ask("PUT", f"/accounts/{account}/cfd_tunnel/{tunnel}/configurations", {"config": {"ingress": [*rules, {"service": "http_status:404"}]}})

    def records(self, zone, host):
        found = self.ask("GET", f"/zones/{zone}/dns_records?per_page=100&name=" + urllib.parse.quote(host)) or []
        return [r for r in found if r.get("name") == host and r.get("type") in ("A", "AAAA", "CNAME")]

    def point(self, zone, host, tunnel):
        target = f"{tunnel}.cfargotunnel.com"
        for r in self.records(zone, host):
            if r["type"] == "CNAME" and r["content"] == target:
                return
            raise Problem(f"{host} already leads somewhere else. Remove its record at Cloudflare first, or use another name.", 409)
        self.ask("POST", f"/zones/{zone}/dns_records", {"type": "CNAME", "proxied": True, "name": host, "content": target, "comment": "Made by Kuraboshi"})

    def unpoint(self, zone, host, tunnel):
        for r in self.records(zone, host):
            if r["type"] == "CNAME" and r["content"] == f"{tunnel}.cfargotunnel.com":
                self.ask("DELETE", f"/zones/{zone}/dns_records/{r['id']}")
