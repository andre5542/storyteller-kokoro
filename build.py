#!/usr/bin/env python
"""epub -> audiobook (per-chapter FLAC tracks + chaptered .m4b) with Kokoro.
Resumable: finished tracks are skipped, so just re-run after an interruption.

usage: build.py book.epub [--voice af_bella] [--speed 1.0] [--only 1-3] [--include-back] [--dry-run] [--no-m4b]
"""
import argparse, os, re, subprocess, sys, time
import numpy as np, soundfile as sf
import ebooklib
from ebooklib import epub
from bs4 import BeautifulSoup

ap = argparse.ArgumentParser()
ap.add_argument("book")
ap.add_argument("--voice", default="af_bella")
ap.add_argument("--speed", type=float, default=1.0)
ap.add_argument("--only", default="", help="track range to convert, e.g. 2 or 2-5 (1-based)")
ap.add_argument("--include-back", action="store_true", help="also read glossary/references")
ap.add_argument("--dry-run", action="store_true", help="show tracks + spoken text start, no audio")
ap.add_argument("--no-m4b", action="store_true")
ap.add_argument("--out", default="")
a = ap.parse_args()

BACK = {"glossary", "references", "acknowledgments", "acknowledgements", "about the author", "copyright"}
DATE_ONLY = re.compile(r"^(\d{1,2} \w+ \d+)")          # "15 May 2975, 11:03:17.154 UTC" -> "15 May 2975"
COORD = re.compile(r"CST\s*$")                           # "23 387 025 000 000 CST" -> dropped

def clean(t):
    t = t.replace(" ", " ")
    return re.sub(r"\s+", " ", t).strip()

def title_case_part(t):
    return t.title() if t.isupper() else t

def load_tracks(path):
    book = epub.read_epub(path)
    meta = {"title": (book.get_metadata("DC", "title") or [("Book",)])[0][0],
            "author": (book.get_metadata("DC", "creator") or [("",)])[0][0]}
    tracks = []
    for idref, _ in book.spine:
        item = book.get_item_with_id(idref)
        if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT:
            continue
        soup = BeautifulSoup(item.get_content(), "html.parser")
        heads = [clean(h.get_text(" ")) for h in soup.find_all(["h1", "h2", "h3"])]
        subs = [clean(h.get_text(" ")) for h in soup.find_all(["h4", "h5"])]
        paras = [clean(p.get_text(" ")) for p in soup.find_all("p")]
        paras = [p for p in paras if p]
        body = " ".join(paras)
        if len(body) < 200 and not re.search(r"ISBN|Copyright", body):                      # cover, title page, toc, blank stubs
            continue
        title = title_case_part(heads[0]) if heads else f"Section {len(tracks)+1}"
        if title.lower() in BACK and not a.include_back:
            continue
        if not heads and re.search(r"ISBN|Copyright|All rights reserved", body):   # copyright page -> spoken title card
            tracks.append({"title": "Title", "head": "", "paras": [f"{meta['title']}. By {meta['author']}."]})
            continue
        spoken_head = []
        if heads:
            h = re.sub(r"^(Chapter \d+):\s*", r"\1. ", title)   # "Chapter 1: X" -> "Chapter 1. X"
            spoken_head.append(h + ".")
        for s in subs:
            if COORD.search(s):                  # polis-clock coordinates: unreadable, drop
                continue
            m = DATE_ONLY.match(s)
            spoken_head.append((m.group(1) if m else s).rstrip(",") + ".")
        tracks.append({"title": title, "head": " ".join(spoken_head), "paras": paras})
    return meta, tracks

meta, tracks = load_tracks(a.book)
slug = re.sub(r"[^a-z0-9]+", "-", meta["title"].lower()).strip("-")
outdir = a.out or f"{slug}-{a.voice}"
os.makedirs(outdir, exist_ok=True)
for i, t in enumerate(tracks, 1):
    t["file"] = os.path.join(outdir, f"{i:02d}_{re.sub(r'[^A-Za-z0-9]+', '_', t['title']).strip('_')[:40]}.flac")

if a.dry_run:
    for i, t in enumerate(tracks, 1):
        n = sum(len(p) for p in t["paras"])
        print(f"{i:2d}. {t['title']!r:45s} {n:6d} chars | {t['head']}")
    print(f"\n{len(tracks)} tracks, {sum(len(p) for t in tracks for p in t['paras'])} chars total")
    sys.exit()

lo, hi = 1, len(tracks)
if a.only:
    lo, _, hi = a.only.partition("-"); lo = int(lo); hi = int(hi or lo)

import torch
from kokoro import KPipeline
dev = "cuda" if torch.cuda.is_available() else "cpu"
print("device:", dev, "| voice:", a.voice, "| out:", outdir, flush=True)
pipe = KPipeline(lang_code=a.voice[0], device=dev)
SR = 24000
gap = np.zeros(int(SR * 0.35), dtype=np.float32)       # pause between paragraphs

def speak(text):
    return [np.asarray(x, dtype=np.float32) for _, _, x in pipe(text, voice=a.voice, speed=a.speed)]

t_all = time.time(); done_s = 0.0
for i, t in enumerate(tracks, 1):
    if not (lo <= i <= hi): continue
    if os.path.exists(t["file"]):
        print(f"[{i}/{len(tracks)}] skip (done) {t['title']}"); continue
    t0 = time.time(); parts = []
    parts += speak(t["head"]) + [gap, gap]
    for k, p in enumerate(t["paras"]):
        parts += speak(p) + [gap]
        if k % 40 == 39:
            print(f"   ...{k+1}/{len(t['paras'])} paragraphs", flush=True)
    audio = np.concatenate(parts)
    tmp = t["file"] + ".part.flac"
    sf.write(tmp, audio, SR, format="FLAC"); os.replace(tmp, t["file"])
    secs = len(audio) / SR; done_s += secs
    print(f"[{i}/{len(tracks)}] {t['title']}: {secs/60:.1f} min audio in {(time.time()-t0)/60:.1f} min "
          f"({secs/(time.time()-t0):.1f}x)", flush=True)

if a.no_m4b: sys.exit()
if not all(os.path.exists(t["file"]) for t in tracks):
    print("\nNot all tracks exist yet, skipping m4b. Re-run to finish."); sys.exit()

# ---- assemble chaptered m4b ----
lst, meta_txt, pos = [], [";FFMETADATA1", f"title={meta['title']}", f"artist={meta['author']}", f"album={meta['title']}", "genre=Audiobook"], 0
for t in tracks:
    ms = int(sf.info(t["file"]).duration * 1000)
    meta_txt += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={pos}", f"END={pos+ms}", f"title={t['title']}"]
    pos += ms
    lst.append("file '" + os.path.abspath(t["file"]).replace("'", "'\\''") + "'")
open(os.path.join(outdir, "files.txt"), "w").write("\n".join(lst))
open(os.path.join(outdir, "chapters.txt"), "w").write("\n".join(meta_txt))
m4b = f"{outdir}/{slug}.m4b"
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", f"{outdir}/files.txt",
                "-i", f"{outdir}/chapters.txt", "-map_metadata", "1", "-map_chapters", "1",
                "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-movflags", "+faststart", m4b], check=True)
print(f"\nDONE -> {m4b}  ({pos/3600000:.1f} h)")
