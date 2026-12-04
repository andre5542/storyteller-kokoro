#!/usr/bin/env python
"""Minimal stand-in for the Storyteller API subset the worker uses (built from reading the source).
It enforces the same rules the real routes do (auth, 409 without both formats, tus metadata
incl. required batchId) so the worker's logic can be tested offline. NOT a substitute for a
live test against the real server."""
import base64, io, json, sys, threading, uuid, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TOKEN = "mock-token"
BOOKS = {}
UPLOADS = {}
JOBS = []
LOCK = threading.Lock()


def make_epub(title):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="c.xhtml" media-type="application/xhtml+xml"/></rootfiles></container>')
        z.writestr("c.xhtml", f"<html><body><h3>{title}</h3><p>Hello from {title}.</p></body></html>")
    return buf.getvalue()


def add_book(title, ebook=True, audiobook=False, language=None):
    uid = str(uuid.uuid4())
    BOOKS[uid] = {"uuid": uid, "title": title,
                  "ebook": {"filepath": f"/data/{title}.epub", "missing": False} if ebook else None,
                  "audiobook": {"filepath": "/x", "missing": False} if audiobook else None,
                  "readaloud": None, "language": language, "authors": [{"name": "Mock Author"}]}
    return uid


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        sys.stderr.write("mock: " + (a[0] % a[1:]) + "\n")

    def send(self, code, body=b"", headers=None, ctype="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def authed(self):
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/api/v2/token":
            f = parse_qs(self.body().decode())
            if f.get("usernameOrEmail") == ["user"] and f.get("password") == ["pw"]:
                return self.send(200, {"access_token": TOKEN, "expires_in": 3_600_000})
            return self.send(401)
        if not self.authed():
            return self.send(401)
        parts = u.path.strip("/").split("/")
        # /api/v2/books/{id}/replace-asset/upload  (tus create)
        if parts[:3] == ["api", "v2", "books"] and parts[4:] == ["replace-asset", "upload"]:
            bid = parts[3]
            meta = {}
            for kv in self.headers.get("Upload-Metadata", "").split(","):
                k, _, v = kv.strip().partition(" ")
                meta[k] = base64.b64decode(v).decode() if v else ""
            for need in ("bookUuid", "format", "filename", "batchId"):
                if not meta.get(need):
                    return self.send(400, f"Missing required metadata: {need}".encode(), ctype="text/plain")
            fid = uuid.uuid4().hex
            UPLOADS[fid] = {"bid": bid, "len": int(self.headers["Upload-Length"]), "data": b"", "meta": meta}
            return self.send(201, headers={"Location": f"/api/v2/books/{bid}/replace-asset/upload/{fid}",
                                           "Tus-Resumable": "1.0.0"})
        if parts[:3] == ["api", "v2", "books"] and len(parts) == 5 and parts[4] == "process":
            b = BOOKS.get(parts[3])
            if not b:
                return self.send(404)
            if not (b["ebook"] and b["audiobook"]):
                return self.send(409, {"message": "Cannot process book: both ebook and audiobook must be present"})
            self.body()
            b["readaloud"] = {"status": "QUEUED", "currentStage": None, "stageProgress": 0, "queuePosition": len(JOBS)}
            JOBS.append(b["uuid"])
            return self.send(204)
        return self.send(404)

    def do_PATCH(self):
        if not self.authed():
            return self.send(401)
        fid = urlparse(self.path).path.rstrip("/").split("/")[-1]
        up = UPLOADS.get(fid)
        if not up:
            return self.send(404)
        off = int(self.headers["Upload-Offset"])
        if off != len(up["data"]):
            return self.send(409)
        up["data"] += self.body()
        if len(up["data"]) >= up["len"]:
            b = BOOKS[up["bid"]]
            if up["meta"]["format"] == "audiobook":
                b["audiobook"] = {"filepath": "/data/" + up["meta"]["filename"], "missing": False,
                                  "bytes": len(up["data"])}
        return self.send(204, headers={"Upload-Offset": str(len(up["data"])), "Tus-Resumable": "1.0.0"})

    def do_GET(self):
        u = urlparse(self.path)
        if not self.authed():
            return self.send(401)
        q = parse_qs(u.query)
        if u.path == "/api/v2/books":
            lim = int(q.get("limit", ["100"])[0]); off = int(q.get("offset", ["0"])[0])
            return self.send(200, list(BOOKS.values())[off:off + lim])
        parts = u.path.strip("/").split("/")
        if parts[:3] == ["api", "v2", "books"] and len(parts) == 5 and parts[4] == "files":
            b = BOOKS.get(parts[3])
            if not b or not b["ebook"]:
                return self.send(404)
            return self.send(200, make_epub(b["title"]), ctype="application/epub+zip")
        return self.send(404)

    def do_HEAD(self):
        self.send(200)


def serve(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if __name__ == "__main__":
    add_book("Mock One"); add_book("Mock Two"); add_book("Has Audio", audiobook=True)
    s = serve(int(sys.argv[1]) if len(sys.argv) > 1 else 18001)
    print("mock on", s.server_address, flush=True)
    threading.Event().wait()
