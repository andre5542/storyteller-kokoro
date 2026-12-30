# storyteller-kokoro

This tool narrates the ebooks on a [Storyteller](https://storyteller.sh/docs/welcome/) server with [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), an AI voice model. It is part of [ereader-setup](https://github.com/andre5542/ereader-setup).

For each book on your priority list that has an ebook but no audiobook, the worker does these steps:

1. Download the ebook from Storyteller.
2. Narrate it with `build.py` into an `.m4b` file with chapters.
3. Upload the `.m4b` file to the book.
4. Start the alignment, so Storyteller lines up the text with the audio.

It waits when two books are in line for alignment. It saves its progress in `worker-state.json`, so you can stop it and run it again.

## Set up

`setup.sh` is for Arch Linux. It installs espeak-ng, uv, ffmpeg, and Kokoro in a Python 3.12 environment, with the CPU version of PyTorch.

```bash
./setup.sh
cp priority.example.txt priority.txt
```

In `priority.txt`, replace the examples with your titles, one on each line, the most important first.

Put your Storyteller account in `~/.config/storyteller-worker.json`, and protect the file with `chmod 600`:

```json
{"server": "https://storyteller.example", "username": "me", "password": "..."}
```

You can also set `STORYTELLER_URL`, `STORYTELLER_USER`, and `STORYTELLER_PASS`.

## Narrate

```bash
.venv/bin/python worker.py probe             # sign in and show the first books
.venv/bin/python worker.py list              # show which books it will narrate
.venv/bin/python worker.py run --once --dry-run
.venv/bin/python worker.py run               # stop when no book is left
.venv/bin/python worker.py run --watch 600   # look for new books every 600 seconds
.venv/bin/python worker.py status
```

`--all` adds the books that are not in `priority.txt`, and `--retry-failed` tries the failed books again. `worker.py --help` lists the other options, such as the voice and the queue size.

`build.py book.epub` narrates one file without a server. `voices.py book.epub` reads the same passage in every voice, so you can compare them.

## What is read

The narrator reads the whole book in its own order: titles and second titles, lists, quotes, and short chapters too. A scene break such as `* * *` is a pause.

It does not read footnotes, note numbers, printed page numbers, or text that the book hides. It also leaves out the contents, copyright, glossary, notes, index, and acknowledgments pages. `build.py` lists each page that it leaves out. To see this list before you narrate, use `--dry-run`:

```bash
.venv/bin/python build.py book.epub --dry-run
```

`--include-back` reads the glossary, notes, index, and acknowledgments too.

## Languages

The worker narrates English and French books, and books with no language tag in the English voice. It skips other languages, unless you add `--any-language`. The result is then usually wrong, because it uses the English voice.

Make sure that the language tag in Storyteller is right, because Storyteller 3 also uses it to choose the alignment model. If the book and its EPUB have no language, the alignment fails.

French uses `ff_siwis`, Kokoro's only French voice, which sounds average. XTTS-v2 or Chatterbox Multilingual are probably better, but they need new code in `speak()` in `build.py`.

## Copy your Audible library

`libation_sync.py` uploads your Audible audiobooks to Storyteller one at a time, so only one is on disk at once. It needs `libationcli` from [Libation](https://github.com/rmcrackan/Libation), already signed in, and the same account file as the worker.

```bash
python libation_sync.py list              # show what it will upload
python libation_sync.py run --limit 3
python libation_sync.py run --asin B0XXXXXXXX --epub-from <book-uuid>
```

`--epub-from` makes a new book from the EPUB of a Storyteller book and the Audible audio, then starts the alignment. The tool skips podcasts. It saves its progress in `libation-state.json`, and it only tries a failed book again if you name it with `--asin`.

## Test

The tests use small made-up books, a mock Storyteller, and a fake narrator, so they need no server and no GPU.

```bash
python -I tests/test_text.py
python -I tests/test_worker.py
```
