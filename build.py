#!/usr/bin/env python
"""epub -> audiobook (per-chapter FLAC tracks + chaptered .m4b) with Kokoro.
Resumable: finished tracks are skipped, so just re-run after an interruption.

usage: build.py book.epub [--voice af_bella] [--speed 1.0] [--only 1-3] [--include-back] [--dry-run] [--no-m4b]
"""
import argparse, os, re, subprocess, sys, time
from book_text import fingerprint, load_tracks

ap = argparse.ArgumentParser()
ap.add_argument("book")
ap.add_argument("--voice", default="af_bella")
ap.add_argument("--speed", type=float, default=1.0)
ap.add_argument("--only", default="", help="track range to convert, e.g. 2 or 2-5 (1-based)")
ap.add_argument("--include-back", action="store_true", help="also read the glossary, notes, index and so on")
ap.add_argument("--dry-run", action="store_true", help="show tracks + spoken text start, no audio")
ap.add_argument("--no-m4b", action="store_true")
ap.add_argument("--out", default="")
a = ap.parse_args()

meta, tracks, left_out = load_tracks(a.book, a.include_back)
if not tracks:
    sys.exit(f"no text found in {a.book}: is it a book of pictures, or a protected file?")
slug = re.sub(r"[^a-z0-9]+", "-", meta["title"].lower()).strip("-")
outdir = a.out or f"{slug}-{a.voice}"
os.makedirs(outdir, exist_ok=True)
for i, t in enumerate(tracks, 1):
    t["file"] = os.path.join(outdir, f"{i:02d}_{re.sub(r'[^A-Za-z0-9]+', '_', t['title']).strip('_')[:40]}_"
                             f"{fingerprint(t, a.voice, a.speed)}.flac")

if a.dry_run:
    size = lambda t: sum(len(x) for _, x in t["parts"])
    for i, t in enumerate(tracks, 1):
        print(f"{i:2d}. {t['title']!r:45s} {size(t):6d} chars | {' '.join(x for _, x in t['parts'])[:60]}")
    print(f"\n{len(tracks)} tracks, {sum(map(size, tracks))} chars total")
for name, why, n in left_out:
    print(f"not read: {name} ({why}, {n} chars)", flush=True)
if a.dry_run:
    sys.exit()

lo, hi = 1, len(tracks)
if a.only:
    lo, _, hi = a.only.partition("-"); lo = int(lo); hi = int(hi or lo)

import numpy as np, soundfile as sf, torch
from kokoro import KPipeline
dev = "cuda" if torch.cuda.is_available() else "cpu"
print("device:", dev, "| voice:", a.voice, "| out:", outdir, flush=True)
pipe = KPipeline(lang_code=a.voice[0], device=dev)
SR = 24000
gap = np.zeros(int(SR * 0.35), dtype=np.float32)       # pause between paragraphs, longer around titles and breaks

def speak(text):
    return [np.asarray(x, dtype=np.float32) for _, _, x in pipe(text, voice=a.voice, speed=a.speed)]

t_all = time.time(); done_s = 0.0
for i, t in enumerate(tracks, 1):
    if not (lo <= i <= hi): continue
    if os.path.exists(t["file"]):
        print(f"[{i}/{len(tracks)}] skip (done) {t['title']}"); continue
    t0 = time.time(); parts = []
    for k, (kind, text) in enumerate(t["parts"]):
        parts += [gap, gap] if kind == "break" else speak(text) + [gap] * (2 if kind == "head" else 1)
        if k % 40 == 39:
            print(f"   ...{k+1}/{len(t['parts'])} paragraphs", flush=True)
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
