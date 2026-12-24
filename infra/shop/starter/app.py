"""Shop Demo: the starter service of the SHOP project. GET /health tells which environment and version run."""
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer


def health() -> dict:
    return {"env": os.environ.get("APP_ENV", "local"), "version": os.environ.get("APP_VERSION", "dev")}


def page() -> str:
    h = health()
    return (f"<!doctype html><title>Shop Demo</title><h1>Shop Demo</h1>"
            f"<p>Environment <b>{h['env']}</b>, version <code>{h['version']}</code></p>")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/health":
            body, kind = json.dumps(health()).encode(), "application/json"
        elif self.path == "/":
            body, kind = page().encode(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
