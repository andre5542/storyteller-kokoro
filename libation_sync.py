#!/usr/bin/env python
"""Libation -> Storyteller: download Audible books one at a time and upload each as a new book.

Per book (only one audiobook is ever on disk):
  1. libationcli liberate <ASIN>   (decrypts to .m4b in a work dir)
  2. tus-upload the audio to Storyteller as a NEW book (/api/v2/books/upload)
  3. confirm the book exists on the server, delete the local file, record the ASIN

Resumable: uploaded ASINs are kept in libation-state.json. Uses the same credentials as
worker.py (~/.config/storyteller-worker.json or STORYTELLER_URL/USER/PASS).

Usage:
  libation_sync.py list                       # not-yet-uploaded books from the Libation library
  libation_sync.py run [--limit 3] [--asin B0...] [--scan] [--dry-run]
"""
import argparse, base64, glob, json, os, re, shutil, subprocess, sys, tempfile, uuid
import urllib.parse

import worker
from worker import Storyteller, ApiError, load_config, load_state, save_state, log

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIO_EXT = (".m4b", ".m4a", ".mp3")


def libation(*a, capture=False):
    cmd = ["libationcli", *a]
    if capture:
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    subprocess.run(cmd, check=True)


def library(scan):
    if scan:
        log("scanning Audible library")
        libation("scan")
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "lib.json")
        libation("export", "--json", "--path", p, capture=True)
        return json.load(open(p))


def pending(lib, state, only):
    out = []
    for b in lib:
        asin = b["AudibleProductId"]
        if only and asin not in only:
            continue
        if b.get("ContentType") == "Episode":  # podcasts
            continue
        if asin in state.get("uploaded", {}) or b.get("AbsentFromLastScan"):
            continue
        if asin in state.get("failed", {}) and not only:  # retry a failure only when named with --asin
            continue
        out.append(b)
    return out


def label(b):
    return f'{b["AudibleProductId"]}  {b["Title"]} - {b["AuthorNames"]}'


def tus_upload_new(api, book_uuid, path, total=1, chunk=8 << 20):
    """Upload one file of a new book; Storyteller creates the book once `total` files have landed."""
    size = os.path.getsize(path)
    name = os.path.basename(path)
    meta = {"bookUuid": book_uuid, "filename": name, "totalFiles": str(total)}
    enc = ",".join(f"{k} {base64.b64encode(v.encode()).decode()}" for k, v in meta.items())
    tus = {"Tus-Resumable": "1.0.0"}
    with api.request("POST", "/api/v2/books/upload", body=b"", raw=True,
                     headers={**tus, "Upload-Length": str(size), "Upload-Metadata": enc}) as r:
        loc = r.headers.get("Location")
    if not loc:
        raise ApiError(0, "tus create returned no Location header")
    loc = urllib.parse.urljoin(api.base + "/", loc)
    offset = 0
    with open(path, "rb") as f:
        while offset < size:
            f.seek(offset)
            buf = f.read(chunk)
            with api.request("PATCH", loc, body=buf, timeout=900, raw=True, headers={
                    **tus, "Upload-Offset": str(offset),
                    "Content-Type": "application/offset+octet-stream"}) as r:
                offset = int(r.headers.get("Upload-Offset", offset + len(buf)))
            log(f"   upload {offset / size:5.0%}")


def server_has(api, book_uuid):
    return any(b.get("uuid") == book_uuid for b in api.books())


def cmd_list(args, state):
    todo = pending(library(args.scan), state, set(args.asin))
    for b in todo:
        print(label(b))
    print(f"{len(todo)} to upload, {len(state.get('uploaded', {}))} already done")


def cmd_run(args, state):
    todo = pending(library(args.scan), state, set(args.asin))
    if args.limit:
        todo = todo[:args.limit]
    log(f"{len(todo)} book(s) to process")
    if args.dry_run:
        for b in todo:
            print("would upload:", label(b))
        return
    cfg = load_config()
    api = Storyteller(cfg["server"], cfg["username"], cfg["password"])
    os.makedirs(args.work, exist_ok=True)
    for b in todo:
        asin = b["AudibleProductId"]
        log(f"== {label(b)}")
        bookdir = os.path.join(args.work, asin)
        shutil.rmtree(bookdir, ignore_errors=True)
        os.makedirs(bookdir)
        try:
            libation("liberate", asin, "--override", f"Books={bookdir}")
            files = sorted(p for p in glob.glob(os.path.join(bookdir, "**", "*"), recursive=True)
                           if p.lower().endswith(AUDIO_EXT))
            if len(files) != 1:
                raise RuntimeError(f"expected 1 audio file, found {len(files)}: {files}")
            book_uuid = str(uuid.uuid4())
            log(f"   uploading {os.path.basename(files[0])} "
                f"({os.path.getsize(files[0]) / 1e6:.0f} MB)")
            extra = []
            if args.epub_from:
                epub = os.path.join(bookdir, re.sub(r"[^\w .-]", "", b["Title"]).strip() + ".epub")
                api.download_ebook(args.epub_from, epub)
                extra = [epub]
            for p in extra + [files[0]]:
                tus_upload_new(api, book_uuid, p, total=1 + len(extra))
            if not server_has(api, book_uuid):
                raise RuntimeError("upload finished but book not found on server")
            if extra:
                api.process(book_uuid)
                log("   alignment started")
            state.setdefault("uploaded", {})[asin] = {"uuid": book_uuid, "title": b["Title"]}
            save_state(args.state, state)
            log("   done")
        except (subprocess.CalledProcessError, RuntimeError, ApiError, OSError) as e:
            state.setdefault("failed", {})[asin] = str(e)[:300]
            save_state(args.state, state)
            log(f"   FAILED: {e}")
        finally:
            if not args.keep:
                shutil.rmtree(bookdir, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["list", "run"])
    ap.add_argument("--state", default=os.path.join(HERE, "libation-state.json"))
    ap.add_argument("--work", default=os.path.join(HERE, "libation-work"))
    ap.add_argument("--asin", action="append", default=[], help="only this ASIN (repeatable)")
    ap.add_argument("--limit", type=int, default=0, help="stop after N books")
    ap.add_argument("--scan", action="store_true", help="rescan Audible library first")
    ap.add_argument("--epub-from", metavar="BOOK_UUID",
                    help="also attach the epub of this existing Storyteller book (new book, same text); use with one --asin")
    ap.add_argument("--keep", action="store_true", help="keep downloaded audio after upload")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    state = load_state(args.state)
    {"list": cmd_list, "run": cmd_run}[args.command](args, state)


if __name__ == "__main__":
    main()
