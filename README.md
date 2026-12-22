# storyteller-kokoro

Narrate the ebooks in a [Storyteller](https://storytellerplatform.com) server
with [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), attach the audio, and
start Storyteller's alignment so the book syncs text and audio.

For each book on your priority list that has an ebook but no audiobook:

1. Download the ebook from Storyteller (the same file your readers use).
2. Narrate it with `build.py` (Kokoro) into a chaptered `.m4b`.
3. Upload the `.m4b` to that book.
4. Trigger processing (`POST /process`) so Storyteller aligns text and audio.

It stops narrating when `--max-queue` books are waiting for alignment. Progress
is kept in `worker-state.json`, so you can stop and re-run.

Part of [ereader-setup](https://github.com/andre5542/ereader-setup).

## Setup

```bash
./setup.sh          # Arch: espeak-ng, uv, ffmpeg, Python 3.12 venv, Kokoro (CPU torch)
cp priority.example.txt priority.txt
```

Credentials, in `~/.config/storyteller-worker.json` (`chmod 600`):

```json
{"server": "https://storyteller.example", "username": "me", "password": "..."}
```

or the env vars `STORYTELLER_URL`, `STORYTELLER_USER`, `STORYTELLER_PASS`.

## Use

```bash
.venv/bin/python worker.py probe             # log in, check API shapes
.venv/bin/python worker.py list              # what would be narrated
.venv/bin/python worker.py run --once --dry-run
.venv/bin/python worker.py run --watch 600   # keep going, poll when idle
.venv/bin/python worker.py status
```

Useful flags: `--voice af_bella`, `--max-queue 2`, `--all` (also books not in
`priority.txt`), `--retry-failed`, `--keep`.

`build.py book.epub` narrates a single file on its own. `voices.py` renders a
sample passage in every voice (including French `ff_siwis`; pass a French epub) to help you pick one.

## Libation import

`libation_sync.py` copies your Audible library into Storyteller as audiobook-only
books, one at a time, so only one audiobook is on disk at once. It needs
[Libation](https://github.com/rmcrackan/Libation)'s `libationcli` (already signed
in) and the same server credentials as `worker.py`.

```bash
python libation_sync.py list              # what would be uploaded
python libation_sync.py run --limit 3     # liberate, upload, record, delete
python libation_sync.py run --asin B0XXXXXXXX --epub-from <book-uuid>
```

`--epub-from` creates a new book that has the epub of an existing Storyteller
book plus the Audible audio, then starts alignment. Podcasts are skipped.
Progress is kept in `libation-state.json`, so you can stop and resume. Titles
Audible refuses to download are recorded as failed and are not retried unless
named with `--asin`.

## Test

No server or GPU needed. It runs against a mock Storyteller and a fake narrator:

```bash
.venv/bin/python -I tests/test_worker.py
```

## Status

In use against a self-hosted Storyteller server. The tests run offline against
a mock. English and French only: the worker picks the voice from the book's
language tag (`en` or untagged -> `--voice`, default `af_bella`; `fr` -> `--voice-fr`,
default `ff_siwis`, the only French Kokoro voice). Books in other languages are
skipped unless you pass `--any-language` (they then get `--voice`, which is
rarely what you want). French needs `espeak-ng` (installed by `setup.sh`).
Storyteller 3 picks its alignment model from that same language tag, or the epub's
own if the server has none, so check it's right. With neither, alignment fails.

Future idea: `ff_siwis` is Kokoro's only French voice and sounds so-so. XTTS-v2 or
Chatterbox Multilingual are likely better; they would need a second backend in
`build.py` (`speak()` is the only place that calls Kokoro).
