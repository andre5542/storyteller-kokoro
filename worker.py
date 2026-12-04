#!/usr/bin/env python
"""Narration worker: Storyteller ebooks -> Kokoro narration -> attach audio -> start alignment.

Loop, per book on the priority list that has an ebook but no audiobook:
  1. download the ebook from Storyteller (the SAME file the Kindle/phone will use)
  2. narrate it with build.py (Kokoro, GPU) -> .m4b
  3. upload the .m4b to that book (tus upload)
  4. POST /process so Storyteller aligns text <-> audio
Narration runs ahead of alignment, but never more than --max-queue books are waiting.
Resumable: progress lives in state.json, finished stages are skipped.

Config: ~/.config/storyteller-worker.json  {"server": "...", "username": "...", "password": "..."}
        (chmod 600) or env STORYTELLER_URL / STORYTELLER_USER / STORYTELLER_PASS.

Usage:
  worker.py probe                 # log in, show server + first books + jobs (checks API shapes)
  worker.py list                  # show priority list matches and what would be narrated
  worker.py run [--once] [--max-queue 2] [--dry-run]
  worker.py status                # state.json + live job status
"""
import argparse, base64, glob, json, os, re, shutil, subprocess, sys, time, uuid
import urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.expanduser("~/.config/storyteller-worker.json")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# --------------------------------------------------------------------------- API client
class Storyteller:
    def __init__(self, server, username, password):
        self.base = server.rstrip("/")
        self.username, self.password = username, password
        self.token = None
        self.token_exp = 0.0

    # -- low level
    def _open(self, req, timeout=60):
        return urllib.request.urlopen(req, timeout=timeout)

    def _auth(self):
        if self.token and time.time() < self.token_exp - 60:
            return
        data = urllib.parse.urlencode(
            {"usernameOrEmail": self.username, "password": self.password}).encode()
        req = urllib.request.Request(self.base + "/api/v2/token", data=data, method="POST")
        try:
            with self._open(req) as r:
                tok = json.load(r)
        except urllib.error.HTTPError as e:
            raise SystemExit(f"login failed: HTTP {e.code} (check username/password)")
        self.token = tok["access_token"]
        # expires_in is documented in ms in the source (`expires * 1000 - now`); be tolerant
        exp = float(tok.get("expires_in", 3_600_000))
        self.token_exp = time.time() + (exp / 1000 if exp > 100_000 else exp)

    def request(self, method, path, body=None, headers=None, timeout=60, raw=False):
        self._auth()
        h = {"Authorization": f"Bearer {self.token}"}
        if headers:
            h.update(headers)
        data = None
        if body is not None and not isinstance(body, (bytes, bytearray)):
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        elif body is not None:
            data = body
        url = path if path.startswith("http") else self.base + path
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        try:
            r = self._open(req, timeout)
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            raise ApiError(e.code, f"{method} {path}: HTTP {e.code} {detail}")
        if raw:
            return r
        with r:
            payload = r.read()
        if not payload:
            return None
        try:
            return json.loads(payload)
        except ValueError:
            return payload

    # -- endpoints
    def books(self, page=100, **params):
        offset = 0
        while True:
            q = urllib.parse.urlencode({**params, "limit": page, "offset": offset})
            batch = self.request("GET", f"/api/v2/books?{q}")
            if not isinstance(batch, list):
                batch = batch.get("books", []) if isinstance(batch, dict) else []
            yield from batch
            if len(batch) < page:
                return
            offset += page

    def download_ebook(self, book_uuid, dest):
        r = self.request("GET", f"/api/v2/books/{book_uuid}/files?format=ebook",
                         timeout=300, raw=True)
        tmp = dest + ".part"
        with r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        os.replace(tmp, dest)

    def upload_audiobook(self, book_uuid, filepath, chunk=8 << 20):
        """tus resumable upload; Storyteller attaches the file on the final chunk."""
        size = os.path.getsize(filepath)
        name = os.path.basename(filepath)
        meta = {"bookUuid": book_uuid, "format": "audiobook", "filename": name,
                "batchId": str(uuid.uuid4())}
        enc = ",".join(f"{k} {base64.b64encode(v.encode()).decode()}" for k, v in meta.items())
        tus = {"Tus-Resumable": "1.0.0"}
        r = self.request("POST", f"/api/v2/books/{book_uuid}/replace-asset/upload", body=b"",
                         headers={**tus, "Upload-Length": str(size), "Upload-Metadata": enc},
                         raw=True)
        with r:
            loc = r.headers.get("Location")
        if not loc:
            raise ApiError(0, "tus create returned no Location header")
        loc = urllib.parse.urljoin(self.base + "/", loc)
        offset = 0
        with open(filepath, "rb") as f:
            while offset < size:
                f.seek(offset)
                buf = f.read(chunk)
                r = self.request("PATCH", loc, body=buf, timeout=600, raw=True, headers={
                    **tus, "Upload-Offset": str(offset),
                    "Content-Type": "application/offset+octet-stream"})
                with r:
                    offset = int(r.headers.get("Upload-Offset", offset + len(buf)))
                log(f"   upload {offset / size:5.0%}")

    def process(self, book_uuid, restart=None):
        q = f"?restart={restart}" if restart else ""
        self.request("POST", f"/api/v2/books/{book_uuid}/process{q}", body={})


class Transient(Exception):
    """Network/server hiccup: retry later instead of failing the book."""


def is_transient(e):
    return (isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError))
            or (isinstance(e, ApiError) and (e.status == 0 or e.status >= 500)))


class ApiError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status = status


# --------------------------------------------------------------------------- helpers
def load_config():
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        cfg = json.load(open(CONFIG_PATH))
    cfg["server"] = os.environ.get("STORYTELLER_URL", cfg.get("server", ""))
    cfg["username"] = os.environ.get("STORYTELLER_USER", cfg.get("username", ""))
    cfg["password"] = os.environ.get("STORYTELLER_PASS", cfg.get("password", ""))
    if not all(cfg.values()):
        raise SystemExit(f"need server/username/password: set env STORYTELLER_URL/USER/PASS "
                         f"or write {CONFIG_PATH} (chmod 600)")
    return cfg


def load_state(path):
    return json.load(open(path)) if os.path.exists(path) else {}


def save_state(path, state):
    tmp = path + ".tmp"
    json.dump(state, open(tmp, "w"), indent=2)
    os.replace(tmp, path)


def has(book, kind):
    v = book.get(kind)
    return bool(v) and not (isinstance(v, dict) and v.get("missing"))


def book_label(b):
    return f'{b.get("title", "?")} [{str(b.get("uuid", ""))[:8]}]'


def read_priority(path):
    out = []
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if line:
                out.append(line)
    return out


def match_priority(entries, books):
    """Ordered, de-duplicated list of (entry, book). Exact title beats substring."""
    seen, out = set(), []
    for e in entries:
        el = e.lower()
        if UUID_RE.match(e):
            hits = [b for b in books if str(b.get("uuid", "")).lower() == el]
        else:
            hits = [b for b in books if (b.get("title") or "").lower() == el]
            if not hits:
                hits = [b for b in books if el in (b.get("title") or "").lower()]
        if not hits:
            log(f"  priority entry matches no book: {e!r}")
        elif len(hits) > 1:
            log(f"  priority entry {e!r} matches {len(hits)} books; taking all")
        for b in hits:
            if b["uuid"] not in seen:
                seen.add(b["uuid"])
                out.append((e, b))
    return out


def find_m4b(outdir):
    files = sorted(glob.glob(os.path.join(outdir, "*.m4b")))
    return files[0] if files else None


def narrate(cfg_args, epub, outdir, voice):
    if cfg_args.narrate_cmd:
        cmd = [c.format(epub=epub, outdir=outdir, voice=voice) for c in
               cfg_args.narrate_cmd.split()]
    else:
        cmd = [cfg_args.python, os.path.join(HERE, "build.py"), epub,
               "--voice", voice, "--out", outdir]
    log("   narrate: " + " ".join(cmd))
    subprocess.run(cmd, check=True)
    m4b = find_m4b(outdir)
    if not m4b:
        raise RuntimeError(f"narration finished but no .m4b in {outdir}")
    return m4b


ACTIVE = ("QUEUED", "PROCESSING")


def ra_status(book):
    ra = book.get("readaloud") or {}
    return ra.get("status")


def active_jobs(api):
    """Books whose alignment is queued or running (server 2.14.x reports this on the book itself)."""
    return [b for b in api.books() if ra_status(b) in ACTIVE]


def refresh_states(api, state):
    """Move processing books to done/failed based on the book's readaloud status."""
    if not any(st.get("stage") == "processing" for st in state.values()):
        return
    by_uuid = {b["uuid"]: b for b in api.books()}
    for uid, st in state.items():
        if st.get("stage") != "processing":
            continue
        b = by_uuid.get(uid)
        if not b:
            continue
        s = ra_status(b)
        if s == "ALIGNED":
            st["stage"], st["finished"] = "done", time.strftime("%F %T")
            log(f"readaloud done: {st.get('title')}")
        elif s in ("ERROR", "STOPPED"):
            st["stage"], st["error"] = "failed", f"alignment {s}"
            log(f"alignment {s}: {st.get('title')}")


# --------------------------------------------------------------------------- commands
def cmd_probe(api, args):
    log(f"server {api.base}")
    api._auth()
    log("login ok")
    n = 0
    for b in api.books(page=20):
        if n < 5:
            keys = {k: (type(v).__name__) for k, v in b.items()}
            log(f"book: {book_label(b)} ebook={has(b, 'ebook')} audiobook={has(b, 'audiobook')} "
                f"readaloud={has(b, 'readaloud')}")
            if n == 0:
                log("  fields: " + json.dumps(keys))
        n += 1
        if n >= 5:
            break
    act = [b for b in api.books() if ra_status(b) in ACTIVE]
    log("alignment active: " + ("; ".join(
        f"{b['title']} {ra_status(b)} {b['readaloud'].get('currentStage')} "
        f"{(b['readaloud'].get('stageProgress') or 0):.0%}" for b in act) or "none"))


def voice_for(b, args):
    """Pick the narrator voice from the server `language` tag (BCP-47): en -> --voice, fr -> --voice-fr.
    Untagged books get --voice (check those by hand). Other languages -> None (skipped), or --voice with --any-language."""
    lang = (b.get("language") or "").strip().lower().replace("_", "-").split("-")[0]
    if not lang or lang == "en":
        return args.voice
    if lang == "fr":
        return args.voice_fr
    return args.voice if args.any_language else None


def candidates(api, args):
    books = list(api.books())
    entries = read_priority(args.priority)
    if not entries and not args.all:
        raise SystemExit(f"{args.priority} is empty or missing (one title or uuid per line); or use --all")
    matched = match_priority(entries, books)
    if args.all:   # every other book on the server, after the priority ones, by title
        seen = {b["uuid"] for _, b in matched}
        matched += [("(all)", b) for b in sorted(books, key=lambda b: (b.get("title") or "").lower())
                    if b["uuid"] not in seen]
    return [(e, b) for e, b in matched
            if has(b, "ebook") and not has(b, "audiobook") and voice_for(b, args)], matched


def cmd_list(api, args):
    todo, matched = candidates(api, args)
    state = load_state(args.state)
    for e, b in matched:
        st = state.get(b["uuid"], {}).get("stage", "-")
        note = ("TODO" if (e, b) in todo else
                ("already has audiobook" if has(b, "audiobook") else
                 "no ebook" if not has(b, "ebook") else f"skip: language {b.get('language')}"))
        print(f"{note:22s} state={st:11s} {book_label(b)}")


def cmd_status(api, args):
    state = load_state(args.state)
    refresh_states(api, state)
    save_state(args.state, state)
    for uid, st in state.items():
        print(f'{st.get("stage", "?"):11s} {st.get("title")} {st.get("error", "")}')
    for b in active_jobs(api):
        ra = b["readaloud"]
        print(f'ALIGN {ra.get("status"):10s} {b.get("title")} {ra.get("currentStage")} '
              f'{(ra.get("stageProgress") or 0):.0%} queuePos={ra.get("queuePosition")}')


def run_step(api, args):
    """One scheduling pass. Returns ("stop",), ("sleep", seconds) or ("again",)."""
    state = load_state(args.state)
    refresh_states(api, state)
    save_state(args.state, state)
    # recover books whose audio was uploaded but whose alignment was never started
    for uid, st in state.items():
        if st.get("stage") == "uploaded" and not args.dry_run:
            try:
                api.process(uid)
                st["stage"], st["started"] = "processing", time.strftime("%F %T")
                log(f"alignment started for previously uploaded: {st.get('title')}")
            except ApiError as e:
                if is_transient(e):
                    raise
                st["stage"], st["error"] = "failed", str(e)[:300]
            save_state(args.state, state)
    todo, _ = candidates(api, args)
    todo = [(e, b) for e, b in todo
            if state.get(b["uuid"], {}).get("stage") not in ("done", "processing")
            and (args.retry_failed or state.get(b["uuid"], {}).get("stage") != "failed")]
    if not todo:
        log("nothing left to narrate")
        return ("sleep", args.watch) if (args.watch and not args.once) else ("stop",)
    waiting = len(active_jobs(api))  # books queued/aligning
    if waiting >= args.max_queue:
        log(f"{waiting} alignment job(s) queued/running (max {args.max_queue}); waiting")
        return ("stop",) if args.once else ("sleep", 120)
    process_book(api, args, state, todo[0][1])
    return ("stop",) if args.once else ("again",)


def cmd_run(api, args):
    lock = os.path.join(args.work, ".lock")
    os.makedirs(args.work, exist_ok=True)
    if os.path.exists(lock):
        pid = open(lock).read().strip()
        if pid.isdigit() and os.path.exists(f"/proc/{pid}"):
            raise SystemExit(f"another worker is running (pid {pid})")
    open(lock, "w").write(str(os.getpid()))
    try:
        fails = 0
        while True:
            try:
                action = run_step(api, args)
                fails = 0
            except (Transient, urllib.error.URLError, TimeoutError, ConnectionError, ApiError) as e:
                if isinstance(e, ApiError) and not is_transient(e):
                    raise
                fails += 1
                log(f"server unreachable or busy ({str(e)[:120]}); retry {fails}/{args.max_retries} in 5 min")
                if fails >= args.max_retries:
                    raise SystemExit("giving up after repeated network errors; re-run to resume")
                time.sleep(300)
                continue
            if action[0] == "stop":
                return
            if action[0] == "sleep":
                time.sleep(action[1])
    finally:
        if os.path.exists(lock):
            os.remove(lock)


def process_book(api, args, state, book):
    uid = book["uuid"]
    st = state.setdefault(uid, {"title": book.get("title")})
    st.pop("error", None)
    wd = os.path.join(args.work, uid)
    os.makedirs(wd, exist_ok=True)
    epub = os.path.join(wd, "book.epub")
    log(f"=== {book_label(book)}")
    if args.dry_run:
        log("   dry run: would download, narrate, upload, process")
        return
    try:
        if not os.path.exists(epub):
            log("   downloading ebook")
            api.download_ebook(uid, epub)
        st["stage"] = "downloaded"; save_state(args.state, state)

        outdir = os.path.join(wd, "audio")
        m4b = find_m4b(outdir) if os.path.isdir(outdir) else None
        if not m4b or not st.get("narrated"):
            t0 = time.time()
            m4b = narrate(args, epub, outdir, voice_for(book, args))
            st["narrated"] = True
            st["narrate_min"] = round((time.time() - t0) / 60, 1)
        st["stage"] = "narrated"; save_state(args.state, state)

        log(f"   uploading {os.path.basename(m4b)} ({os.path.getsize(m4b) / 1e6:.0f} MB)")
        api.upload_audiobook(uid, m4b)
        st["stage"] = "uploaded"; save_state(args.state, state)

        api.process(uid)
        st["stage"], st["started"] = "processing", time.strftime("%F %T")
        save_state(args.state, state)
        log("   alignment queued")
        if not args.keep:
            shutil.rmtree(outdir, ignore_errors=True)
    except (ApiError, subprocess.CalledProcessError, RuntimeError, OSError) as e:
        if is_transient(e):
            save_state(args.state, state)
            raise Transient(str(e)) from e
        st["stage"], st["error"] = "failed", str(e)[:300]
        save_state(args.state, state)
        log(f"   FAILED: {e}")
        # keep the finished narration (.m4b) so a retry only re-uploads; drop the bulky FLAC tracks
        if find_m4b(os.path.join(wd, "audio")):
            for f in glob.glob(os.path.join(wd, "audio", "*.flac")):
                os.remove(f)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["probe", "list", "run", "status"])
    ap.add_argument("--priority", default=os.path.join(HERE, "priority.txt"))
    ap.add_argument("--state", default=os.path.join(HERE, "worker-state.json"))
    ap.add_argument("--work", default=os.path.join(HERE, "worker-work"))
    ap.add_argument("--voice", default="af_bella", help="voice for English (and untagged) books")
    ap.add_argument("--voice-fr", default="ff_siwis", help="voice for French books")
    ap.add_argument("--python", default=sys.executable, help="python used to run build.py")
    ap.add_argument("--narrate-cmd", default="", help="override narrator; {epub} {outdir} {voice} placeholders")
    ap.add_argument("--max-queue", type=int, default=2, help="max alignment jobs waiting before narrating more")
    ap.add_argument("--all", action="store_true", help="also process books not named in priority.txt (after the listed ones)")
    ap.add_argument("--any-language", action="store_true", help="narrate books in other languages too, using --voice (Kokoro voices here: English and French only, so the result is usually wrong)")
    ap.add_argument("--once", action="store_true", help="process at most one book")
    ap.add_argument("--watch", type=int, default=0, help="seconds to poll for new work when idle (0 = exit)")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep narrated audio after upload")
    ap.add_argument("--max-retries", type=int, default=24, help="consecutive network failures before giving up (5 min apart)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    api = Storyteller(cfg["server"], cfg["username"], cfg["password"])
    {"probe": cmd_probe, "list": cmd_list, "run": cmd_run, "status": cmd_status}[args.command](api, args)


if __name__ == "__main__":
    main()
