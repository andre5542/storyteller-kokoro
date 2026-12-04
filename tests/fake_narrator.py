#!/usr/bin/env python
"""Stand-in for build.py: writes a 2-second tone as <outdir>/book.m4b so the worker's
download -> narrate -> upload -> process chain can be tested without Kokoro/GPU."""
import os, subprocess, sys
epub, outdir = sys.argv[1], sys.argv[2]
voice = sys.argv[3] if len(sys.argv) > 3 else ""
os.makedirs(outdir, exist_ok=True)
out = os.path.join(outdir, "book.m4b")
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-c:a", "aac", "-b:a", "32k", out], check=True)
print("fake narration of", epub, "voice", voice, "->", out)
