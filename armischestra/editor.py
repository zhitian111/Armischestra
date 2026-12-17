"""Local editor, sharing the same rehearsal function as the CLI."""
import json
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .project import EXAMPLES, ROOT, parse_project, rehearse
from .show import load_json
from .console import Console, archive_view, simulate


class EditorHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def console_request(self, endpoint):
        host = self.headers.get("Host")
        port = self.server.server_port
        if (host not in (f"127.0.0.1:{port}", f"localhost:{port}")
                or self.headers.get("X-Armischestra") != "console"
                or (self.command == "POST" and (self.headers.get("Origin") != "http://"+host
                    or self.headers.get_content_type() != "application/json"))):
            self.send_json(403, {"error": "请从本机编辑器访问控制台"})
            return
        console = self.server.console
        try:
            if self.command == "GET":
                if endpoint == "state":
                    result = console.snapshot(self.headers.get("X-Image-Id"),
                                              resume=self.headers.get("X-Resume-Project") == "1")
                elif endpoint == "settings":
                    result = console.settings()
                else:
                    raise ValueError("不支持的查询")
            else:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 32 * 1024 * 1024:
                    raise ValueError("控制请求大小不正确")
                body = json.loads(self.rfile.read(length))
                if endpoint == "start":
                    result = console.start(body)
                elif endpoint == "stop":
                    result = console.stop(body["id"])
                elif endpoint == "settings":
                    result = console.save(body)
                elif endpoint in ("archive", "simulate"):
                    fn = archive_view if endpoint == "archive" else simulate
                    result = fn(parse_project(body["project"]), console.archive)
                else:
                    raise ValueError("不支持的操作")
            self.send_json(200, result)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            self.send_json(400, {"error": str(exc)})

    def log_request(self, code="-", size="-"):
        if not self.path.startswith("/api/console/state"):
            super().log_request(code, size)

    def send_json(self, status, value):
        body = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/console/"):
            return self.console_request(urlsplit(self.path).path.removeprefix("/api/console/"))
        if urlsplit(self.path).path == "/api/example":
            self.send_json(HTTPStatus.OK, load_json(EXAMPLES / "schrade-lab.armischestra.json"))
        else:
            super().do_GET()

    def do_POST(self):
        endpoint = urlsplit(self.path).path
        if endpoint.startswith("/api/console/"):
            return self.console_request(endpoint.removeprefix("/api/console/"))
        if endpoint not in ("/api/rehearse", "/api/validate"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0:
                raise ValueError("请求中缺少工程 JSON")
            project = parse_project(json.loads(self.rfile.read(length)))
            if endpoint == "/api/rehearse":
                sim = rehearse(project.stage, project.show)
                result = {"events": sim.events, "duration_s": sim.time_s}
            else:
                result = {"ok": True}
        except (ValueError, KeyError, RuntimeError, TypeError, OverflowError) as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        self.send_json(HTTPStatus.OK, result)


class EditorServer(ThreadingHTTPServer):
    # Windows permits two listeners on the same port with SO_REUSEADDR.
    allow_reuse_address = False


def serve(port, open_control=False):
    handler = partial(EditorHandler, directory=str(ROOT / "editor"))
    try:
        server = EditorServer(("127.0.0.1", port), handler)
    except OSError:
        if not open_control:
            raise
        # A second double-click should reopen the existing local console.
        from http.client import HTTPConnection
        import webbrowser
        local = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            local.request("GET", "/api/console/state", headers={"X-Armischestra":"console"})
            resp = local.getresponse()
            if resp.status == 200 and "state" in json.loads(resp.read()):
                webbrowser.open(f"http://127.0.0.1:{port}/#control")
                return
        finally:
            local.close()
        raise
    with server as httpd:
        httpd.console = Console()
        print(f"编辑器已启动 http://127.0.0.1:{httpd.server_port}/  （Ctrl+C 退出）", flush=True)
        if open_control:
            import webbrowser
            webbrowser.open(f"http://127.0.0.1:{httpd.server_port}/#control")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.console.close()
