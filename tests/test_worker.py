#!/usr/bin/env python
"""Offline end-to-end test of worker.py against tests/mock_storyteller.py. Run: python -I tests/test_worker.py"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import mock_storyteller as m

srv = m.serve(0)
port = srv.server_address[1]
m.add_book("Mock One"); m.add_book("Mock Two"); m.add_book("Has Audio", audiobook=True); m.add_book("Not Listed")
tmp = tempfile.mkdtemp()
prio = os.path.join(tmp, "priority.txt")
open(prio, "w").write("# comment\nmock one\nMock Two\nHas Audio\nNo Such Book\n")
env = {**os.environ, "STORYTELLER_URL": f"http://127.0.0.1:{port}", "STORYTELLER_USER": "user",
       "STORYTELLER_PASS": "pw"}
common = ["--priority", prio, "--state", os.path.join(tmp, "state.json"), "--work", os.path.join(tmp, "work"),
          "--narrate-cmd", f"{sys.executable} {HERE}/fake_narrator.py {{epub}} {{outdir}} {{voice}}"]


def worker(*a, check=True):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "worker.py"), *a, *common],
                       env=env, capture_output=True, text=True)
    print(r.stdout, r.stderr[-400:] if r.returncode else "")
    if check:
        assert r.returncode == 0, f"worker {a} failed"
    return r


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        sys.exit(1)


worker("probe")
r = worker("list")
ok("TODO" in r.stdout and "already has audiobook" in r.stdout and "matches no book" in r.stdout,
   "list: finds TODO books, skips ones with audio, reports unknown entries")

# max-queue 1: first run narrates one book and queues a job; second run must refuse to start another
worker("run", "--once", "--max-queue", "1")
ok(len(m.JOBS) == 1, "run: one book narrated, uploaded and queued for alignment")
ok(sum(1 for b in m.BOOKS.values() if b["audiobook"]) == 2, "audiobook attached to the book")
worker("run", "--once", "--max-queue", "1")
ok(len(m.JOBS) == 1, "run: backpressure, no second job while one is queued")

m.BOOKS[m.JOBS[0]]["readaloud"]["status"] = "ALIGNED"
worker("run", "--once", "--max-queue", "1")
ok(len(m.JOBS) == 2, "run: next book starts once the queue drains")
r = worker("status")
ok("done" in r.stdout and "processing" in r.stdout, "status: reflects job results")
state = json.load(open(os.path.join(tmp, "state.json")))
ok(all(s["stage"] in ("done", "processing") for s in state.values()), "state.json stages consistent")
worker("run", "--once", "--max-queue", "5")
ok(len(m.JOBS) == 2, "run: nothing left to narrate -> no new jobs")

# failure path: process returns 409 if audio missing
m.add_book("Priority Late")
open(prio, "a").write("Priority Late\n")
# language -> voice: French gets --voice-fr, English/untagged get --voice, others are skipped
m.BOOKS.clear(); m.JOBS.clear()
m.add_book("Un Livre", language="fr-FR"); m.add_book("A Book", language="en-GB"); m.add_book("Ein Buch", language="de")
open(prio, "w").write("Un Livre\nA Book\nEin Buch\n")
r = worker("list")
ok(r.stdout.count("TODO") == 2 and "skip: language de" in r.stdout, "list: fr and en are TODO, de is skipped")
r = worker("run", "--max-queue", "5", "--voice", "af_test", "--voice-fr", "ff_test")
ok("voice ff_test" in r.stdout + r.stderr and "voice af_test" in r.stdout + r.stderr, "run: French book uses the French voice, English the English one")
ok(len(m.JOBS) == 2, "run: German book not narrated")
bad = {**env, "STORYTELLER_PASS": "wrong"}
r = subprocess.run([sys.executable, os.path.join(ROOT, "worker.py"), "probe", *common], env=bad,
                   capture_output=True, text=True)
ok(r.returncode != 0 and "login failed" in (r.stdout + r.stderr), "bad password -> clear error")
print("\nALL PASSED")
