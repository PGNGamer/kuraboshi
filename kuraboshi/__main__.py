"""Start Kuraboshi:  python -m kuraboshi"""
import os
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import uvicorn

from .api import create_app
from .core import make_code

# Where Kuraboshi keeps its files and accounts. In practice mode this is a
# "data" folder next to the code.
DATA = Path(os.environ.get("KURABOSHI_DATA", Path(__file__).resolve().parent.parent / "data"))
# 127.0.0.1 means only this computer can open it. An installed server sets this
# to the whole network, together with a certificate so the connection is encrypted.
HOST = os.environ.get("KURABOSHI_HOST", "127.0.0.1")
PORT = int(os.environ.get("KURABOSHI_PORT", "8710"))
SYSTEM = os.environ.get("KURABOSHI_SYSTEM", "pretend")
CERT, KEY = os.environ.get("KURABOSHI_CERT"), os.environ.get("KURABOSHI_KEY")
RUN = os.environ.get("KURABOSHI_RUN")  # where the server's own screen reads the setup code
# "storage" is Kuraboshi (files, trash bin). "hosting" is the game hosting system.
EDITION = os.environ.get("KURABOSHI_EDITION", "storage")
if EDITION == "hosting":
    # Each edition keeps its own accounts and files, and its own address.
    if "KURABOSHI_DATA" not in os.environ:
        DATA = DATA.with_name("data-hosting")
    PORT = int(os.environ.get("KURABOSHI_PORT", "8720"))


class ToHttps(BaseHTTPRequestHandler):
    """Plain http does nothing except send people to the encrypted address."""

    def do_GET(self):
        host = (self.headers.get("Host") or "kuraboshi.local").rsplit(":", 1)[0]
        if not all(c.isalnum() or c in ".-" for c in host):
            host = "kuraboshi.local"
        self.send_response(302)
        self.send_header("Location", f"https://{host}/")
        self.end_headers()

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


def trusted_too(ssl_context, public):
    """Shows the certificate that phones trust to whoever asks for its name, and the
    server's own to everybody else. Notices by itself when it is renewed."""
    known = {"at": None, "context": None}

    def choose(connection, name, _):
        try:
            if not name or not name.endswith(".ts.net"):
                return
            at = public.stat().st_mtime_ns
            if at != known["at"]:
                fresh = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                fresh.load_cert_chain(public)
                known.update(at=at, context=fresh)
            connection.context = known["context"]
        except (OSError, ValueError) as exc:
            if not isinstance(exc, FileNotFoundError):
                print(f"The trusted certificate can't be used: {exc}", flush=True)
    ssl_context.sni_callback = choose


def main():
    if HOST != "127.0.0.1" and not CERT:
        raise SystemExit("Refusing to open to the network without an encrypted connection.")
    code_file = Path(RUN) / "setup-code" if RUN else None
    app = create_app(DATA, SYSTEM, edition=EDITION,
                     on_setup=(lambda: code_file.unlink(missing_ok=True)) if code_file else None)
    core = app.state.core
    if code_file:
        code_file.unlink(missing_ok=True)
        if core.needs_setup():
            core.setup_code = make_code()
            code_file.write_text(core.setup_code)
    if CERT:
        threading.Thread(target=ThreadingHTTPServer((HOST, 80), ToHttps).serve_forever, daemon=True).start()
    print(f"\n  {'Game hosting' if EDITION == 'hosting' else 'Kuraboshi'} is running. "
          f"Open  {'https' if CERT else 'http'}://{HOST}:{PORT}  in your browser.")
    print("  Press Ctrl+C in this window to stop it.\n", flush=True)
    config = uvicorn.Config(app, host=HOST, port=PORT, log_level="warning", ssl_certfile=CERT, ssl_keyfile=KEY)
    config.load()
    if CERT:
        trusted_too(config.ssl, Path(CERT).with_name("public.pem"))
    uvicorn.Server(config).run()


if __name__ == "__main__":
    main()
