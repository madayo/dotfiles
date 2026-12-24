"""Serve local applications under URLs named after their directories."""
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get("SESSION_DASHBOARD_PORT", "42673"))


def load_apps(root):
    apps = {}
    for folder in sorted(root.iterdir()):
        slug = folder.name
        web = folder / "web"
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or slug == "health":
            continue
        if not (web / "index.html").is_file():
            continue
        application = None
        if (folder / "app.py").is_file():
            application = import_module(f"{slug}.app").Application()
        apps[slug] = (web.resolve(), application)
    return apps


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, data, content_type="application/json; charset=utf-8"):
        if isinstance(data, (dict, list)):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", self.content_security_policy())
        self.end_headers()
        self.wfile.write(data)

    def content_security_policy(self):
        policy = "default-src 'self'; frame-ancestors 'none'; form-action 'self'"
        slug = urlsplit(self.path).path.removeprefix("/").partition("/")[0]
        entry = self.server.apps.get(slug)
        # Only an app that asks for it may use inline styles (a script is still not allowed to run).
        if entry and getattr(entry[1], "inline_styles", False):
            policy = policy.replace("default-src 'self';", "default-src 'self'; style-src 'self' 'unsafe-inline';")
        return policy

    def not_found(self):
        return self.respond(HTTPStatus.NOT_FOUND, {"error": "見つかりません。"})

    def allowed_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def index(self):
        links = "".join(
            f'<li><a href="/{slug}/">{escape(getattr(app, "title", slug))}</a></li>'
            for slug, (_, app) in self.server.apps.items()
        )
        page = (
            '<!doctype html><html lang="ja"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>ローカルアプリ</title><link rel="stylesheet" href="/index.css">'
            f'<main><h1>ローカルアプリ</h1><ul>{links}</ul></main></html>'
        )
        return self.respond(HTTPStatus.OK, page.encode(), "text/html; charset=utf-8")

    def static_file(self, web, path):
        try:
            relative = unquote(path).removeprefix("/") or "index.html"
            asset = (web / relative).resolve()
            if not asset.is_relative_to(web):
                return self.not_found()
            data = asset.read_bytes()
        except (OSError, ValueError):
            return self.not_found()
        content_type = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type == "application/javascript":
            content_type += "; charset=utf-8"
        return self.respond(HTTPStatus.OK, data, content_type)

    def do_GET(self):
        if not self.allowed_host():
            return self.respond(HTTPStatus.FORBIDDEN, {"error": "ローカルの URL を使用してください。"})

        url = urlsplit(self.path)
        if url.path == "/health":
            return self.respond(HTTPStatus.OK, {"ok": True})
        if url.path == "/":
            return self.index()
        if url.path == "/index.css":
            return self.static_file(ROOT, url.path)

        slug, separator, path = url.path.removeprefix("/").partition("/")
        entry = self.server.apps.get(slug)
        if entry is None:
            return self.not_found()
        if not separator:
            self.send_response(HTTPStatus.PERMANENT_REDIRECT)
            self.send_header("Location", f"/{slug}/" + ("?" + url.query if url.query else ""))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        web, app = entry
        if path.startswith("api/"):
            handler = getattr(app, "get", None)
            if handler:
                return handler(self, "/" + path, url.query)
            return self.not_found()
        return self.static_file(web, path)

    def do_POST(self):
        if not self.allowed_host() or self.headers.get("Origin") != f"http://{self.headers['Host']}":
            return self.respond(HTTPStatus.FORBIDDEN, {"error": "この操作はローカル画面から実行してください。"})

        path = urlsplit(self.path).path
        slug, _, path = path.removeprefix("/").partition("/")
        entry = self.server.apps.get(slug)
        handler = getattr(entry[1], "post", None) if entry and path.startswith("api/") else None
        if handler:
            return handler(self, "/" + path)
        return self.not_found()

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with ThreadingHTTPServer(("0.0.0.0", PORT), Handler) as server:
        server.apps = load_apps(ROOT)
        logging.info("Local apps listening on port %d: %s", PORT, ", ".join(server.apps))
        server.serve_forever()
