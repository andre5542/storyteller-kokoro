#!/usr/bin/env python
"""Render the same passage from the book in every Kokoro voice (English, plus French ff_siwis) -> voices/<voice>.wav
usage: voices.py book.epub [--chapter 1] [--offset 400] [--chars 450] [--only af_heart,bm_george]"""
import argparse, os, re, time
import numpy as np, soundfile as sf, torch

VOICES = {
 'a': "af_heart af_alloy af_aoede af_bella af_jessica af_kore af_nicole af_nova af_river af_sarah af_sky "
      "am_adam am_echo am_eric am_fenrir am_liam am_michael am_onyx am_puck am_santa".split(),
 'b': "bf_alice bf_emma bf_isabella bf_lily bm_daniel bm_fable bm_george bm_lewis".split(),
 'f': ["ff_siwis"],   # French (needs espeak-ng); pass a French epub
}
ap = argparse.ArgumentParser()
ap.add_argument("book"); ap.add_argument("--chapter", type=int, default=1)
ap.add_argument("--offset", type=int, default=400); ap.add_argument("--chars", type=int, default=450)
ap.add_argument("--only", default="")
a = ap.parse_args()

import ebooklib
from ebooklib import epub
from bs4 import BeautifulSoup
docs = [re.sub(r"\s+", " ", BeautifulSoup(i.get_content(), "html.parser").get_text(" ")).strip()
        for i in epub.read_epub(a.book).get_items_of_type(ebooklib.ITEM_DOCUMENT)]
docs = [d for d in docs if len(d) > 500]
t = docs[a.chapter][a.offset:]
t = t[t.find(". ") + 2:][: a.chars]            # start at a sentence boundary
t = t[: t.rfind(".") + 1]                       # end at a sentence boundary
print("PASSAGE:", t, "\n")

from kokoro import KPipeline
dev = 'cuda' if torch.cuda.is_available() else 'cpu'
print("device:", dev)
os.makedirs("voices", exist_ok=True)
only = set(filter(None, a.only.split(",")))
for lang, names in VOICES.items():
    pipe = None
    for v in names:
        if only and v not in only: continue
        out = f"voices/{v}.wav"
        if os.path.exists(out): continue
        pipe = pipe or KPipeline(lang_code=lang, device=dev)
        t0 = time.time()
        audio = np.concatenate([np.asarray(x) for _, _, x in pipe(t, voice=v)])
        sf.write(out, audio, 24000)
        print(f"{v:12s} {len(audio)/24000:5.1f}s audio, {time.time()-t0:4.1f}s to render")
print("done -> voices/   (play with: mpv voices/*.wav   or   for f in voices/*.wav; do echo $f; ffplay -nodisp -autoexit -loglevel quiet $f; done)")
