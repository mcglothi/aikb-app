"""The store with real files and real Git. Test names carry the finding they guard: B, C and F from round 3, S and W
from round 4, R1 to R6 from the format 4 review, N from round 2."""
from contextlib import suppress
import errno
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from time import perf_counter
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aikb_app.storage import ledger, records
from aikb_app.storage.ledger import (DIR, HELD, WORKSPACE, Answer, BackupDiffers, Index, Reason, ReviewRequired, Store, encode, read,
                    restore, workspace_file)
from aikb_app.storage.records import EXT, OPEN, b32, file_name, new_id, split_name
from aikb_app.storage.tips import read_shared
from test_records import ALL, WS, add, cand, change, damaged, dismiss, item, mem, rec, ref, reject, retract

HERE = Path(__file__).resolve().parent
LINKS = os.name != "nt"
ADD, KEEP = rec(add("m", "SECRET"), n="a"), rec(add("keep", "K"), n="k")
DEL, NEW = rec(change("delete", "m", None, ADD), n="d"), rec(add("new", "N"), n="n")
OLD, REST, DONE = {"m": "SECRET", "keep": "K"}, {"keep": "K"}, {"keep": "K", "new": "N"}


def git(root, *args, check=True):
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                           "-c", "protocol.file.allow=always", "-c", "init.defaultBranch=main", *args], cwd=root, env=env,
                          capture_output=True, check=check, text=True)


def commit(root, message="c"):
    git(root, "add", "-A")
    git(root, "commit", "--allow-empty", "-m", message)


def put(store, *records, folder="", damage=None):
    """Write record files directly, as Git would."""
    (store.folder / folder).mkdir(parents=True, exist_ok=True)
    for r in records:
        (store.folder / folder / item(r).name).write_bytes(encode(r) if damage is None else damage)


def path(store, record):
    return store.folder / item(record).name


def child(code, *args, **kwargs):
    return subprocess.Popen([sys.executable, "-B", "-c", "from test_ledger import *\n" + code, *map(str, args)],
                            cwd=HERE, stdout=subprocess.PIPE, text=True, **kwargs)


def sql(statement):
    def run(state):
        db = sqlite3.connect(state)
        db.execute(statement)
        db.commit()
        db.close()
    return run


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.s = self.device("a", ADD, KEEP)

    def device(self, name, *records):
        folder = self.base / name / DIR
        folder.mkdir(parents=True)
        (folder / WORKSPACE).write_bytes(workspace_file(WS))
        s = Store(folder.parent, self.base / (name + "-state"))
        put(s, *records)
        return s

    def empty(self, name):
        (self.base / name).mkdir()
        return self.base / name

    def again(self, store=None, new=False):
        """The same folder in a new process, or on a new device."""
        store = store or self.s
        self.n = getattr(self, "n", 0) + 1
        return Store(store.root, self.base / f"new-{self.n}" if new else store.local)

    def values(self, store=None):
        return self.names((store or self.s).recall(ALL).values)

    def names(self, values):
        known = {mem(n): n for n in ("m", "keep", "new", "q", "x", "y", "z", "tmp")}
        return {known.get(m, m): v for m, v in values.items()}

    def codes(self, store=None):
        a = (store or self.s).recall(ALL)
        self.assertEqual(a.complete, not a.reasons)
        return {r.code for r in a.reasons}

    def expect(self, store, values, *codes, notices=None, new=True):
        """On this and the next call, in a new process and on a new device."""
        for s in (store, store, self.again(store), *([self.again(store, new=True)] if new else [])):
            self.assertEqual((self.values(s), self.codes(s)), (values, set(codes)))
            if notices is not None:
                self.assertEqual({r.code for r in s.recall(ALL).notices}, set(notices))

    def save(self, *entries, store=None, **k):
        s = store or self.s
        return s.save(s.make(*entries, **k))


class Saving(Case):
    def test_save_edit_delete_resolve(self):
        s, m = self.s, mem("x")
        self.save(add("x", "1"))
        self.save({**change("replace", "x", "2"), "parents": s.tip(m)})
        self.expect(s, {**OLD, "x": "2"})
        with self.assertRaises(ReviewRequired):
            self.save(add("x", "other"))
        put(s, rec(add("x", "other")))
        self.expect(s, OLD, "disputed")
        with self.assertRaises(ReviewRequired):
            self.save({**change("replace", "x", "3"), "parents": s.tip(m)[:1]})
        self.save(s.outstanding(m, "3", "personal"))
        self.expect(s, {**OLD, "x": "3"})
        self.save({**change("delete", "x", None), "parents": s.tip(m)})
        self.expect(s, OLD)
        with self.assertRaisesRegex(ValueError, "nothing to settle"):
            s.outstanding(mem("unheard"), "v", "personal")

    def test_details_delete_and_restore(self):
        s, m = self.s, mem("x")
        original = add("x", "é茶", "work/apollo", candidate=cand("é茶", "work/apollo"),
                       observed_at="2026-12-01", valid_from="2026-12-02", valid_to="2026-12-31",
                       source={"note": "notes.md", "section": "Tea", "revision": "abc"})
        r = self.save(original, created_at="2026-12-03", by="owner")
        edit = self.save(change("replace", "x", "coffee", r + ":0", scope="work/apollo",
                                candidate=original["candidate"]))
        deleted = self.save(change("delete", "x", None, edit + ":0", scope="work/apollo"))
        details = self.again().details(m)
        history = {h["revision"]: h for h in details["history"]}
        self.assertIsNone(details["value"])
        self.assertEqual(details["tips"], [deleted + ":0"])
        self.assertEqual(history[r + ":0"]["entry"], original)
        self.assertEqual(history[r + ":0"]["record"]["created_at"], "2026-12-03")
        self.assertEqual(history[edit + ":0"]["undo"], {"restore": [r + ":0"]})
        self.assertEqual(history[deleted + ":0"]["undo"], {"restore": [edit + ":0"]})
        restored = {**original, "kind": "replace", "parents": details["tips"]}
        restored_ref = self.save(restored)
        details = self.again().details(m)
        self.assertEqual(details["value"], "é茶")
        self.assertEqual(details["tips"], [restored_ref + ":0"])
        self.assertEqual(len(details["history"]), 4)
        self.assertIsNone(s.details(mem("unknown")))
        next(h for h in details["history"] if h["revision"] == r + ":0")["entry"]["value"] = "tampered"
        self.assertEqual(next(h for h in s.details(m)["history"] if h["revision"] == r + ":0")["entry"], original)

    def test_details_dispute_and_import_undo(self):
        s, m = self.s, mem("x")
        seed = rec(add("x", "tea"), op="import")
        coffee = rec(change("replace", "x", "coffee", seed))
        water = rec(change("replace", "x", "water", seed))
        put(s, seed, coffee, water)
        details = s.details(m)
        history = {h["revision"]: h for h in details["history"]}
        self.assertEqual(set(details["tips"]), {ref(coffee), ref(water)})
        self.assertEqual({history[k]["entry"]["value"] for k in details["tips"]}, {"coffee", "water"})
        self.assertEqual(details["reasons"], ["disputed"])
        self.assertIsNone(details["value"])
        self.assertEqual(history[ref(seed)]["undo"], {"retract": mem("import")})
        self.save(s.undo_entry(mem("import")))
        self.assertIn("retract", {h["entry"]["kind"] for h in s.details(m)["history"]})

    def test_details_missing_import_retract(self):
        seed = rec(add("x", "tea"), op="import")
        edit = rec(change("replace", "x", "coffee", seed))
        undo = rec(retract("import", seed))
        put(self.s, edit, undo)
        details = self.s.details(mem("x"))
        self.assertIn(ref(undo), details["tips"])
        self.assertLessEqual(set(details["tips"] + details["active_tips"]),
                             {h["revision"] for h in details["history"]})

    def test_details_paused_recall(self):
        s = self.s
        self.assertEqual(s.details(mem("m"))["value"], OLD["m"])
        s.state.unlink()
        details = s.details(mem("m"))
        self.assertIsNone(details["value"])
        self.assertEqual(details["reasons"], ["history_lost"])
        self.assertIn(ref(ADD), {h["revision"] for h in details["history"]})
        self.assertEqual(details["reasons"], [r.code for r in s.recall(ALL).reasons])
        s.accept_lost_history()
        self.assertEqual(s.details(mem("m"))["value"], OLD["m"])
        s.folder.rename(s.root / "_records.gone")
        details = s.details(mem("m"))
        self.assertIsNone(details["value"])
        self.assertEqual(details["reasons"], ["records_folder_unavailable"])
        self.assertEqual(details["reasons"], [r.code for r in s.recall(ALL).reasons])

    def test_details_unreadable_subfolder(self):
        self.values()
        sub = self.s.folder / "locked"
        sub.mkdir()
        real = os.listdir
        def ls(path):
            if Path(path) == sub:
                raise PermissionError
            return real(path)
        with patch("os.listdir", ls):
            details = self.s.details(mem("m"))
            self.assertIsNone(details["value"])
            self.assertEqual(details["reasons"], ["unreadable_record"])
            self.assertEqual(details["reasons"], [r.code for r in self.s.recall(ALL).reasons])
        self.assertEqual(self.s.details(mem("m"))["value"], OLD["m"])

    def test_details_dismissed_damage(self):
        put(self.s, DEL, damage=b"cut")
        self.assertEqual(self.s.details(mem("m"))["reasons"], ["damaged_record"])
        dismissal = self.save(dismiss(damaged(DEL, b"cut").ref))
        details = self.again().details(mem("m"))
        self.assertEqual(details["value"], OLD["m"])
        self.assertEqual(details["reasons"], [])
        self.assertIn(dismissal + ":0", {h["revision"] for h in details["history"]})
        self.assertNotIn(dismissal + ":0", {h["revision"] for h in self.s.details(mem("keep"))["history"]})

    def test_outstanding_new_memory_with_damaged_rejection(self):
        rejection = rec(reject("tea"))
        put(self.s, rejection, damage=b"cut")
        with self.assertRaises(ReviewRequired) as err:
            self.save(add("x", "tea", candidate=cand("tea")))
        flaw = damaged(rejection, b"cut").ref
        self.assertEqual(err.exception.problems, {flaw: "damaged_record"})
        entry = self.s.outstanding(mem("x"), "tea", "personal", candidate=cand("tea"))
        self.assertEqual(entry["parents"], [flaw])
        self.save(entry)
        self.assertEqual(self.again().recall(ALL).values[mem("x")], "tea")

    def test_outstanding_new_memory_ignores_dismissed_rejection(self):
        rejection = self.save(reject("tea"))
        self.save(dismiss(rejection))
        with self.assertRaisesRegex(ValueError, "nothing to settle"):
            self.s.outstanding(mem("x"), "tea", "personal", candidate=cand("tea"))
        other = self.save(reject("tea"))
        entry = self.s.outstanding(mem("x"), "tea", "personal", candidate=cand("tea"))
        self.assertEqual(entry["parents"], [other + ":0"])
        self.save(entry)
        self.assertEqual(self.s.recall(ALL).values[mem("x")], "tea")

    def test_outstanding_owner_wording_with_unrelated_candidate(self):
        rejection = self.save(reject("tea"))
        entry = self.s.outstanding(mem("m"), "tea", "personal", candidate=cand("unrelated"))
        self.assertNotIn(rejection + ":0", entry["parents"])
        self.save(entry)
        self.assertEqual(self.s.recall(ALL).values[mem("m")], "tea")

    def test_outstanding_with_supplied_candidate(self):
        s, m = self.s, mem("x")
        reject_ref = self.save(reject("original"))
        with self.assertRaises(ValueError):
            s.outstanding(m, "edited", "personal")
        entry = s.outstanding(m, "edited", "personal", candidate=cand("original"))
        self.assertEqual(entry["parents"], [reject_ref + ":0"])
        self.assertEqual(entry["candidate"], cand("original"))
        self.save(entry)
        self.assertEqual(s.recall(ALL).values[m], "edited")
        second = self.save(reject("original"))
        entry = s.outstanding(m, "third value", "personal", candidate=cand("original"))
        self.assertIn(second + ":0", entry["parents"])
        self.assertEqual(entry["candidate"], cand("original"))
        self.save(entry)
        self.assertEqual(s.recall(ALL).values[m], "third value")
        self.save(reject("original"))
        self.assertNotIn(m, s.recall(ALL).values)

    def test_outstanding_does_not_override_required_candidate(self):
        self.save(add("x", "tea", candidate=cand("tea")))
        with self.assertRaises(ValueError):
            self.s.outstanding(mem("x"), "tea", "personal", candidate=cand("coffee"))

    def test_known_scopes_and_recall_grants(self):
        s = self.s
        added = self.save(add("x", "secret", "work/apollo"))
        self.save(change("delete", "x", None, added + ":0", scope="work/apollo"))
        self.save(add("y", "other", "work/private"))
        self.save(add("z", "work", "work"))
        self.assertEqual(s.scopes(), ["personal", "work", "work/apollo", "work/private"])
        self.assertEqual(s.recall(["work/apollo"]).values, {})
        self.assertEqual(s.recall(["work"]).values, {mem("z"): "work"})
        self.assertEqual(s.recall(["personal"]).values, {mem("m"): "SECRET", mem("keep"): "K"})
        self.assertEqual(s.recall(["work/unknown"]), self.s.recall(["work/apollo"]))

    def test_contains_rejected_and_dismissal(self):
        self.save(add("x", "Allergy: peanuts", "work", candidate=cand("Allergy: peanuts", "work")))
        reject_ref = self.save(reject("Allergy: peanuts", "work"))
        for text in ("Allergy: peanuts", "Chat note: Allergy: peanuts (confirmed)",
                     "Chat note: (Allergy: peanuts).", "so,  ALLERGY:\n\u00a0 Peanuts ok"):
            self.assertTrue(self.s.contains_rejected(text, "work"), text)
            self.assertFalse(self.s.contains_rejected(text, "personal"), text)
        for text in ("Allergy: peanutss", "Allergy: almonds and peanuts", ""):
            self.assertFalse(self.s.contains_rejected(text, "work"), text)
        details = self.s.details(mem("x"))
        rejection = next(h for h in details["history"] if h["entry"]["kind"] == "reject")
        self.assertEqual(rejection["undo"], {"dismiss": reject_ref})
        self.assertEqual(details["reasons"], ["rejected"])
        self.save(dismiss(reject_ref))
        self.assertFalse(self.s.contains_rejected("Allergy: peanuts", "work"))
        details = self.s.details(mem("x"))
        self.assertEqual(details["value"], "Allergy: peanuts")
        self.assertTrue(next(h for h in details["history"] if h["entry"]["kind"] == "reject")["dismissed"])
        self.assertIn("dismiss", {h["entry"]["kind"] for h in details["history"]})

    def test_contains_rejected_punctuation_and_unicode(self):
        import unicodedata
        for text in ("tea", "Likes coffee.", "(maybe) moves in May", "(cider)", "café crème", "éclair", "J\u030c"):
            self.save(reject(text))
        for text in ('note "Likes coffee." end', 'x "(maybe) moves in May", y', "a ((cider)) b",
                     "x " + unicodedata.normalize("NFD", "café crème") + " y", "tea!", "x J\u030c y"):
            self.assertTrue(self.s.contains_rejected(text, "personal"), text)
        for text in ("a teapot here", "x Éclair y", "... !!"):
            self.assertFalse(self.s.contains_rejected(text, "personal"), text)

    def test_contains_rejected_long_text(self):
        long = " ".join(f"w{i}" for i in range(90))
        self.save(reject(long))
        self.assertTrue(self.s.contains_rejected(long, "personal"))
        self.assertFalse(self.s.contains_rejected("x " + long + " y", "personal"))
        short = " ".join(f"w{i}" for i in range(40))
        self.save(reject(short))
        self.assertTrue(self.s.contains_rejected("x " + short + " y", "personal"))
        for text in ("word " * 40000, " ".join(f"word{i}" for i in range(30000))[:200000]):
            self.assertEqual(len(text), 200000)
            start = time.monotonic()
            self.assertFalse(self.s.contains_rejected(text, "personal"))
            self.assertLess(time.monotonic() - start, 10)  # under 1 s on a new Mac, 4 s on a mid-range laptop
        start = time.monotonic()
        self.assertFalse(self.s.contains_rejected("!" * 3000 + " tea " + "?" * 3000, "personal"))
        self.assertLess(time.monotonic() - start, 10)  # under 1 s on a new Mac, 4 s on a mid-range laptop

    def test_contains_rejected_hostile_punctuation(self):
        rejected = {records.candidate("w", "personal", "likes tea.")}
        for text in ("(" * 10000 + "a" + ")" * 10000, ("(" * 16 + "a" + ")" * 16 + " ") * 500):
            start = perf_counter()
            self.assertFalse(records.contains_rejected(text, "w", "personal", rejected))
            self.assertLess(perf_counter() - start, 2)
        self.assertTrue(records.contains_rejected("(" * 500 + "Likes tea.)" + ")" * 500, "w", "personal", rejected))

    def test_contains_rejected_interior_punctuation(self):
        for statement, text in (("likes tea", "foo—likes tea—bar"), ("likes tea", "note:likes tea"),
                                ("likes tea", "foo(likes tea)"), ("likes tea", "(likes tea)bar"),
                                ("likes tea", "likes tea/coffee"), ("likes tea", '"likes tea"—really'),
                                ("喜欢茶", "他说：喜欢茶。"), ("любит чай", "он:любит чай")):
            with self.subTest(text=text):
                self.assertTrue(records.contains_rejected(text, WS, "personal", {cand(statement)}))
        for text in ("steam", "tea-cup", "tea's", "tea’s", "my_tea", "tea‑cup"):
            self.assertFalse(records.contains_rejected(text, WS, "personal", {cand("tea")}), text)
        start = perf_counter()
        self.assertFalse(records.contains_rejected(("a!" * 20 + " ") * 500, WS, "personal", {cand("tea")}))
        self.assertLess(perf_counter() - start, 2)

    def test_retry_sends_the_same_bytes(self):
        r = self.s.make(add("x", "1"))
        self.assertEqual(self.s.save(r), self.s.save(r))
        self.assertEqual(self.again().save(r), item(r).ref)
        self.assertEqual(len(list(self.s.folder.glob("*" + EXT))), 3)

    def test_c4_combined_action(self):
        with self.assertRaisesRegex(ValueError, "both used and rejected"):
            self.save(add("x", "v", candidate=cand("v")), reject("v"))
        put(self.s, rec(reject("v")))
        with self.assertRaises(ReviewRequired) as e:
            self.save(add("x", "v", candidate=cand("v")), basis={"type": "policy"})
        self.assertEqual(set(e.exception.problems.values()), {"rejected"})
        self.expect(self.s, OLD)
        self.save(self.s.make(change("resolve", "x", "v", rec(reject("v"), n="none"), candidate=cand("v")))["entries"][0] | {
            "parents": [k for k, _, _ in self.s.index.deciding["candidate", cand("v")]]})
        self.expect(self.s, {**OLD, "x": "v"})

    def test_affected_is_shown_first_and_changes_nothing(self):
        s = self.s
        hint = [rec(add(n, "same", candidate=cand("same")), op="o") for n in "xy"]
        put(s, *hint)
        want = {mem("x"): ("same", None), mem("y"): ("same", None)}
        self.assertEqual(s.affected(s.make(s.undo_entry(mem("o")))), want)
        self.assertEqual(s.affected(s.make(reject("same"))), {m: ("same", OPEN) for m in want})
        self.expect(s, {**OLD, "x": "same", "y": "same"})

    def test_undo_an_import_of_many_files(self):
        s = self.s
        for part in range(3):
            self.save(*(add(f"i{part}-{n}", f"text {n}", candidate=cand(f"text {n}")) for n in range(100)), basis={"type": "policy"},
                      operation={"id": mem("op"), "part": part + 1, "of": 3})
        self.assertEqual(len(self.values()), 302)
        m = mem("i1-7")
        self.save({**change("replace", "i1-7", "mine", candidate=cand("text 7")), "parents": s.tip(m)})
        self.save(s.undo_entry(mem("op")))
        self.expect(s, OLD, "disputed")
        self.save(s.outstanding(m, "mine", "personal"))
        self.assertEqual((self.values(), self.codes()), ({**OLD, m: "mine"}, set()))

    def test_k1_undo_of_an_import_that_undid_another(self):
        s, m, one, two = self.s, mem("x"), mem("op1"), mem("op2")
        self.save(add("x", "old"), operation={"id": one, "part": 1, "of": 1})
        self.save(s.undo_entry(one), add("y", "new"), operation={"id": two, "part": 1, "of": 1})
        self.save(s.outstanding(m, "old", "personal"))
        self.expect(s, {**OLD, "x": "old", "y": "new"})
        self.save(s.undo_entry(two))
        self.expect(s, OLD, "disputed")
        self.save(s.outstanding(m, "old", "personal"))
        self.expect(s, {**OLD, "x": "old"})
        with self.assertRaisesRegex(ValueError, "no import"):
            s.undo_entry(mem("unheard"))

    def test_k1_a_fault_costs_one_memory(self):
        self.save(add("x", "1", scope="work"))
        real = Index.view
        def view(index, memory, live=None):
            if memory in (mem("m"), mem("x")):
                raise KeyError("scope")
            return real(index, memory, live)
        for s in (self.s, self.again(new=True)):
            s.recall(ALL)  # the fault may come before or after the memory was first shown
            with patch.object(Index, "view", view):
                put(s, rec(add("m", "again")), rec(change("delete", "x", None, "a" * 26 + ":0", scope="work")))
                for _ in range(2):
                    self.assertEqual(s.recall(["personal"]), Answer({mem("keep"): "K"}, False, (Reason("internal_error", mem("m")),)))
                    self.assertEqual(s.recall(["work"]), Answer({}, False, (Reason("internal_error", mem("x")),)))

    def test_partly_saved_operation_is_noticed(self):
        self.save(add("x", "1"), operation={"id": mem("op"), "part": 1, "of": 2})
        self.expect(self.s, {**OLD, "x": "1"}, notices=["partial_operation"])
        self.save(add("y", "2"), operation={"id": mem("op"), "part": 2, "of": 2})
        self.expect(self.s, {**OLD, "x": "1", "y": "2"}, notices=[])

    def test_killed_at_every_step(self):
        for phase in ("created", "flushed", "placed"):
            p = child("s = Store(sys.argv[1], sys.argv[2]); s.save(json.loads(sys.argv[3]), lambda p: os._exit(42) if p == sys.argv[4] else None)",
                      self.s.root, self.s.local, json.dumps(DEL), phase)
            p.communicate()
            self.assertEqual(p.returncode, 42)
            self.expect(self.s, REST if phase == "placed" else OLD)
        self.save(add("x", "1"))
        self.assertEqual(list(self.s.local.glob("draft-*")), [])

    def other_volumes(self):
        """(a folder where renaming from local state fails, whether it really does)"""
        def refuse(source, target, real=os.replace):
            if Path(source).parent == self.s.local and Path(target).parent == self.s.folder:
                raise OSError(errno.EXDEV, "simulated")
            real(source, target)
        yield self.s, patch("os.replace", refuse)
        for n, home in enumerate(filter(None, (os.environ.get("AIKB_OTHER_VOLUME"), "/dev/shm"))):
            if os.path.isdir(home) and os.stat(home).st_dev != os.stat(self.base).st_dev:
                tmp = tempfile.TemporaryDirectory(dir=home)
                self.addCleanup(tmp.cleanup)
                s = Store.create(tmp.name, self.base / f"far-state-{n}")
                shutil.copy(self.s.folder / WORKSPACE, s.folder)
                put(s, ADD, KEEP)
                yield s, patch.object(self, "volume", f"real-{n}")

    volume = "simulated"

    def test_f3_local_state_on_another_volume(self):
        for s, how in self.other_volumes():
            with how, self.subTest(self.volume):
                git(s.root, "init")
                self.save(add("x", "1"), store=s)
                self.expect(s, {**OLD, "x": "1"})
                self.assertEqual([p.name for p in s.outbox.iterdir()], [".gitignore"])
                for phase in ("created", "flushed", "placed"):
                    with patch.object(Path, "unlink"), self.assertRaises(KeyboardInterrupt):  # as if killed: nothing is tidied up
                        calls = []
                        def step(p):
                            calls.append(p)
                            if p == phase and list(s.outbox.glob("draft-*")) or p == phase == "placed":
                                raise KeyboardInterrupt
                        s.save(s.make({**change("replace", "x", phase), "parents": s.tip(mem("x"))}), step)
                    left = list(s.outbox.glob("draft-*"))
                    self.assertEqual(len(left), phase != "placed")
                    value = self.values(s)["x"]
                    self.expect(s, {**OLD, "x": value})
                    self.assertEqual(value == phase, phase == "placed")
                    commit(s.root)
                    self.assertNotIn("aikb-draft", git(s.root, "ls-files").stdout + git(s.root, "status", "--short").stdout)
                    s.backup(self.empty(f"bk-{self.volume}-{phase}"))
                    self.assertEqual([p for p in (self.base / f"bk-{self.volume}-{phase}").rglob("*draft*")], [])
                    self.save(add("t" + phase, "tidies up", scope="none"), store=s)
                    self.assertEqual([p.name for p in s.outbox.iterdir()], [".gitignore"])
                foreign = s.outbox / "draft-otherdevice-1"
                foreign.write_bytes(b"x")
                self.save(add("y", "2"), store=s)
                self.assertEqual(sorted(p.name for p in s.outbox.iterdir()), [".gitignore", foreign.name])
                self.assertEqual(list(s.local.glob("draft-*")), [])

    @unittest.skipUnless(LINKS, "links need rights on Windows")
    def test_f3_a_linked_draft_folder_is_refused(self):
        (self.s.root / ".aikb-draft").symlink_to(self.empty("elsewhere"))
        with self.assertRaisesRegex(ValueError, "link"):
            self.save(add("x", "1"))
        self.assertEqual(os.listdir(self.base / "elsewhere"), [])

    @unittest.skipUnless(LINKS, "links need rights on Windows")
    def test_b1_a_linked_ignore_file_is_refused(self):
        for text in (b"mine", b"*\n"):
            for s, how in self.other_volumes():
                with how, self.subTest(self.volume, text=text):
                    outside = self.base / "outside"
                    outside.write_bytes(text)
                    shutil.rmtree(s.outbox, ignore_errors=True)
                    s.outbox.mkdir()
                    (s.outbox / ".gitignore").symlink_to(outside)
                    with self.assertRaisesRegex(ValueError, "link"):
                        self.save(add("x", "1"), store=s)
                    self.assertEqual((outside.read_bytes(), os.listdir(s.outbox)), (text, [".gitignore"]))
                    self.expect(s, OLD)
                    (s.outbox / ".gitignore").unlink()

    def test_b1_the_ignore_file_is_whole_or_absent(self):
        for before in (None, b"", b"*\n"):
            for s, how in self.other_volumes():
                with how, self.subTest(self.volume, before=before):
                    shutil.rmtree(s.outbox, ignore_errors=True)
                    ignore = s.outbox / ".gitignore"
                    if before is not None:
                        s.outbox.mkdir()
                        ignore.write_bytes(before)
                    real, seen = ledger.write_file, []
                    def dies(target, raw):
                        if Path(target).parent != s.outbox:
                            return real(target, raw)
                        Path(target).write_bytes(b"")
                        seen.append(ignore.read_bytes() if ignore.exists() else None)
                        raise KeyboardInterrupt
                    with patch("aikb_app.storage.ledger.write_file", dies), self.assertRaises(KeyboardInterrupt):
                        self.save(add("x", "1"), store=s)
                    self.assertEqual(seen, [before])
                    if before is None:
                        ignore.write_bytes(b"*\n")  # by another device
                    self.save(add("x", "1"), store=s)
                    self.assertEqual((os.listdir(s.outbox), ignore.read_bytes()), ([".gitignore"], b"*\n"))

    def test_disk_full(self):
        r = self.s.make(add("x", "1"))
        for target in ("os.replace", "aikb_app.storage.ledger.write_file"):
            with patch(target, side_effect=OSError(errno.ENOSPC, "full")), self.assertRaises(OSError):
                self.s.save(r)
            self.assertEqual(self.values(), OLD)
        full = sqlite3.OperationalError("full")
        full.sqlite_errorcode = sqlite3.SQLITE_FULL
        real, calls = Store._remember, []
        def remember(s, db):
            calls.append(1)
            if s.unsaved:
                raise full
            real(s, db)
        with patch.object(Store, "_remember", remember):
            self.s.save(r)  # durable as a file, though it cannot be remembered yet
            self.assertEqual(self.values(), {**OLD, "x": "1"})
        self.values()
        path(self.s, r).unlink()
        self.assertEqual((self.values(self.again()), self.codes(self.again())), (OLD, {"missing_file"}))

    def test_writer_waits_reader_does_not(self):
        p = child("s = Store(sys.argv[1], sys.argv[2])\nwith s._write():\n print('locked', flush=True)\n time.sleep(1.5)", self.s.root, self.s.local)
        self.assertEqual(p.stdout.readline().strip(), "locked")
        start = time.monotonic()
        put(self.s, NEW)
        self.assertEqual(self.values(), {**OLD, "new": "N"})
        self.assertLess(time.monotonic() - start, .8)
        self.s.patience = .1
        with self.assertRaisesRegex(TimeoutError, "retry"):
            self.save(add("x", "1"))
        self.s.patience = 30
        self.save(add("x", "1"))
        self.assertGreater(time.monotonic() - start, 1)
        p.communicate()

    def test_n4_steady_saving_does_not_starve_readers_or_backups(self):
        put(self.s, *(rec(add(f"r{i}", "v")) for i in range(2000)))
        self.values()
        p = child("s = Store(sys.argv[1], sys.argv[2]); s.recall(ALL); print('go', flush=True); end = time.time() + 3; i = 0\n"
                  "while time.time() < end: s.save(rec(add(f'n{i}', 'v'))); i += 1\nprint(i)", self.s.root, self.s.local)
        p.stdout.readline()
        waits, n = [], 0
        while p.poll() is None:
            start = time.monotonic()
            self.assertTrue(self.s.recall(ALL).complete)
            waits.append(time.monotonic() - start)
            if n < 2:
                self.s.backup(self.empty(f"bk{n}"))
                restore(self.base / f"bk{n}", self.empty(f"out{n}"))
                n += 1
        self.assertGreater(int(p.communicate()[0]), 10)
        self.assertLess(max(waits), 1)

    def test_c5_grants_and_opaque_reasons(self):
        canary = "password-CANARY" + EXT
        (self.s.folder / canary).write_bytes(b"bad")
        put(self.s, rec(add("x", "1", scope="work")), rec(add("x", "2", scope="work")))
        a = self.s.recall(["personal"])
        self.assertEqual((self.names(a.values), a.reasons), (OLD, (Reason("damaged_record"),)))
        self.assertIn(Reason("disputed", mem("x")), self.s.recall(["work"]).reasons)
        self.assertEqual(self.s.recall().values, {})
        with self.assertRaises(ValueError):
            self.s.recall("work")


class Files(Case):
    def test_b2_intact_withdrawal_under_any_name(self):
        n = item(DEL).name
        for name in (n.replace(EXT, " 2" + EXT), n.replace(EXT, " (1)" + EXT), n.upper(), n[:26], n[:-7], "sub/deep/" + n, "note.txt", "." + n):
            with self.subTest(name):
                s = self.device("b2-" + hashlib.sha256(name.encode()).hexdigest()[:8], ADD, KEEP)
                (s.folder / name).parent.mkdir(parents=True, exist_ok=True)
                (s.folder / name).write_bytes(encode(DEL).replace(b"\n", b"\r\n"))
                self.expect(s, REST)
                with s._open() as db:  # kept as it was written, whatever Git or a sync tool did to it
                    self.assertEqual(s._bytes(db, item(DEL).ref), encode(DEL))

    def test_a_file_that_replaces_a_folder_during_the_scan(self):
        s, same = self.device("race", ADD, KEEP), self.device("calm", ADD, KEEP)
        real, first = ledger.contents, []
        def early(folder, names):  # read too early: a folder was still there
            if first:
                return real(folder, names)
            first.append(names)
            return dict.fromkeys(names)
        with patch.object(ledger, "contents", early):
            self.assertEqual(s.recall(ALL), same.recall(ALL))
        self.assertTrue(first)
        self.assertEqual(s.recall(ALL), same.recall(ALL))

    def test_a_better_named_copy_arrives_beside_a_known_file(self):
        body = json.dumps({"version": records.LATEST_VERSION + 1, "workspace": WS, "nonce": "a" * 26, "entries": []}, sort_keys=True).encode()
        ref = b32(body, 26)
        raw = b"# AIKB record " + ref.encode() + b"\n\n```json\n" + body + b"\n```\n"
        held = self.s.folder / HELD
        held.mkdir(exist_ok=True)
        (held / file_name(ref, ())).write_bytes(raw)
        before = self.s.recall(ALL)
        (held / "000").mkdir()
        (held / "000" / file_name(ref, ("a" * 10,))).write_bytes(raw)
        self.assertEqual(self.s.recall(ALL), before)

    def test_f1_damaged_withdrawal_under_any_name(self):
        n = item(DEL).name
        for name in (n, n.replace(EXT, " 2" + EXT), n.upper(), "." + n, "Conflicted copy of " + n):
            for raw in (b"", encode(DEL)[:-9], os.urandom(50)):
                s = self.device("f1-" + os.urandom(4).hex(), ADD, KEEP)
                (s.folder / name).write_bytes(raw)
                self.expect(s, REST, "damaged_record")

    def test_untagged_damage_hides_nothing_and_ends_with_the_file(self):
        put(self.s, NEW, damage=b"cut short")
        self.expect(self.s, OLD, "damaged_record")
        path(self.s, NEW).unlink()
        self.expect(self.s, OLD)

    def test_foreign_files_are_ignored(self):
        (self.s.folder / ".DS_Store").write_bytes(b"x")
        (self.s.folder / "README.md").write_bytes(b"notes")
        (self.s.folder / "empty").mkdir()
        self.expect(self.s, OLD, notices=[])

    def test_n10_completed_in_place(self):
        raw = encode(DEL)
        path(self.s, DEL).write_bytes(raw[:50])
        self.expect(self.s, REST, "damaged_record")
        path(self.s, DEL).write_bytes(raw)
        self.expect(self.s, REST)

    def test_r2_unreadable_withdrawal_stays_known(self):
        """Unreadable, then gone: withheld until the intact record arrives or the owner settles it."""
        target = path(self.s, DEL)
        for settle in ("arrives", "resolve", "dismiss"):
            s = self.device("r2-" + settle, ADD, KEEP)
            self.values(s)
            target = path(s, DEL)
            target.write_bytes(encode(DEL))
            real = open
            def locked(p, *a, **k):
                if Path(str(p)) == target:
                    raise PermissionError(errno.EACCES, "locked")
                return real(p, *a, **k)
            with patch("builtins.open", locked):
                self.assertEqual((self.values(s), self.codes(s)), (REST, {"unreadable_record"}))
            target.unlink()
            for x in (s, self.again(s)):
                self.assertEqual((self.values(x), self.codes(x)), (REST, {"unreadable_record"}))
            if settle == "arrives":
                put(s, DEL)
                self.expect(s, REST)
            else:
                [flaw] = s.index.flawed
                self.save(s.outstanding(mem("m"), "SECRET", "personal") if settle == "resolve" else dismiss(flaw), store=s)
                self.expect(s, OLD)
                put(s, DEL)
                self.expect(s, REST, *(["disputed"] if settle == "resolve" else []))

    def test_r2_damaged_withdrawal_stays_known(self):
        put(self.s, DEL, damage=b"")
        self.values()
        path(self.s, DEL).unlink()
        self.assertEqual((self.values(self.again()), self.codes()), (REST, {"damaged_record"}))

    @unittest.skipUnless(LINKS, "links need rights on Windows")
    def test_links_are_never_followed(self):
        outside = self.base / "outside"
        outside.write_bytes(encode(DEL))
        path(self.s, DEL).symlink_to(outside)
        self.expect(self.s, REST, "unreadable_record")
        other = self.device("linked")
        shutil.rmtree(other.folder)
        other.folder.symlink_to(self.s.folder)
        self.assertEqual(self.codes(other), {"records_folder_unavailable"})

    @unittest.skipUnless(LINKS, "links need rights on Windows")
    def test_a_link_inside_the_records_folder_is_reported(self):
        put(self.s, DEL, folder="../elsewhere")
        for target in ("elsewhere", "gone"):
            (self.s.folder / "sub").symlink_to(self.s.root / target)
            self.expect(self.s, OLD, "unreadable_record")
            (self.s.folder / "sub").unlink()
        self.expect(self.s, OLD)

    @unittest.skipUnless(LINKS, "links need rights on Windows")
    def test_a_linked_workspace_file_is_replaced_not_followed(self):
        outside, file = self.base / "outside", self.s.folder / WORKSPACE
        outside.write_bytes(b"mine")
        self.values()
        file.unlink()
        file.symlink_to(outside)
        self.expect(self.s, OLD, "workspace_mismatch", new=False)
        self.s.adopt_workspace()
        self.assertEqual((outside.read_bytes(), file.is_symlink()), (b"mine", False))
        self.expect(self.s, OLD)

    @unittest.skipUnless(LINKS, "links need rights on Windows")
    def test_a_dangling_attributes_link_is_not_followed(self):
        root = self.empty("dangling")
        (root / ".gitattributes").symlink_to(self.base / "outside")
        Store.create(root, self.base / "dangling-state")
        self.assertFalse((self.base / "outside").exists())

    def test_b2_the_order_of_reading_changes_nothing(self):
        """Two copies of a record under its right name, one of them damaged."""
        foreign = {**rec(add("m", "x"), n="f"), "workspace": new_id()}
        real = os.listdir
        for name, record, records in (("withdrawal", DEL, [dismiss(DEL)]), ("addition", NEW, []), ("foreign", foreign, [])):
            for good, bad in ((HELD, "sub"), ("sub", HELD), ("sub", "other"), ("sub", ""), ("", "sub")):
                results = {}
                for backwards in (False, True):
                    s = self.device(os.urandom(4).hex(), ADD, KEEP)
                    raw = encode(record)
                    for folder, copy in ((good, raw), (bad, raw[:60])):
                        (s.folder / folder).mkdir(exist_ok=True)
                        (s.folder / folder / read("", raw, record["workspace"]).name).write_bytes(copy)
                    put(s, *(rec(e, n="q") for e in records), folder=HELD)
                    class Ordered(set):  # `_scan` goes through a set at the top, and lists below it
                        __sub__ = lambda a, b: Ordered(set.__sub__(a, set(b)))
                        __iter__ = lambda a: iter(sorted(set.__iter__(a), reverse=backwards))
                    with patch("os.listdir", lambda p: sorted(real(p), reverse=backwards)), \
                            patch.object(ledger, "set", Ordered, create=True):
                        results[backwards] = first = s.recall(ALL)
                    with self.subTest(name, good=good, bad=bad, backwards=backwards):
                        for later in (s, self.again(s), self.again(s, new=True)):
                            self.assertEqual(later.recall(ALL), first)
                        if name == "withdrawal":
                            self.assertNotIn(mem("m"), first.values)
                self.assertEqual(results[False], results[True])

    @unittest.skipUnless(LINKS and os.getuid() if hasattr(os, "getuid") else False, "needs ordinary rights")
    def test_unreadable_subfolder_is_reported(self):
        put(self.s, DEL, folder="sub")
        (self.s.folder / "sub").chmod(0)
        self.addCleanup((self.s.folder / "sub").chmod, 0o700)
        self.expect(self.s, {}, "unreadable_record")  # it may hold a withdrawal of any memory
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            self.s.backup(self.empty("bk"))
        self.save(add("x", "1"))  # saving goes on
        (self.s.folder / "sub").chmod(0o700)
        self.expect(self.s, {**REST, "x": "1"})

    def test_subfolder_that_disappears_during_the_scan(self):
        (self.s.folder / "sub").mkdir()
        real = os.listdir
        def listdir(p):
            if Path(p).name == "sub":
                os.rmdir(p)
            return real(p)
        with patch("os.listdir", listdir):
            self.assertEqual(self.s.recall(ALL).complete, True)
        self.assertEqual(self.values(), OLD)

    @unittest.skipUnless(LINKS and os.getuid() if hasattr(os, "getuid") else False, "needs ordinary rights")
    def test_f5_nothing_is_shown_beside_a_closed_folder(self):
        for name, mode in ((HELD, 0), ("HELD", 0), ("sub", 0o400), ("a/b", 0)):
            s = self.device("f5-" + os.urandom(4).hex(), ADD, KEEP)
            closed = s.folder / name
            (closed / "deeper").mkdir(parents=True)
            put(s, DEL, folder=name + "/deeper")
            closed.chmod(mode)
            try:
                self.expect(s, {}, "unreadable_record")
            finally:
                closed.chmod(0o700)
            self.expect(s, REST, *(["waiting_for_merge"] if name.lower() == HELD else []))

    def test_c1_late_version_after_a_resolve(self):
        s = self.s
        put(s, rec(add("x", "one")), rec(add("x", "two")))
        self.expect(s, OLD, "disputed")
        self.save(s.outstanding(mem("x"), "chosen", "personal"))
        self.expect(s, {**OLD, "x": "chosen"})
        put(s, rec(add("x", "three")))
        self.expect(s, OLD, "disputed")

    def test_b4_names_reveal_no_statement_or_label(self):
        s = self.s
        def names(*entries):
            before = set(os.listdir(s.folder))
            self.save(*entries)
            return "".join(set(os.listdir(s.folder)) - before)
        first, second = names({**add("x", "positive"), "memory": new_id()}), names({**add("x", "positive"), "memory": new_id()})
        self.assertNotEqual(first, second)  # so a guessed value cannot be checked against a name
        self.assertRegex(first, r"^[a-z2-7]{26}\.aikb-record$")

    def test_r3_candidates_on_disk(self):
        text = "statement"
        for case in ("shed", "kept", "moved", "approved"):
            s, m = self.device("r3-" + case, KEEP), mem("m")
            hint = rec(add("m", text, candidate=cand(text)), basis="policy")
            put(s, hint)
            if case == "shed":
                shed = rec(change("resolve", "m", text, hint))
                with self.assertRaises(ReviewRequired):
                    s.save(shed)
                put(s, shed)
                self.expect(s, REST, "invalid_record")
                continue
            if case == "approved":
                self.save(reject(text), store=s)
                self.expect(s, REST, "rejected")
            scope = "work" if case == "moved" else "personal"
            entry = s.outstanding(m, text, scope) if case == "approved" else change("resolve", "m", text, hint, scope=scope, candidate=cand(text, scope))
            self.assertEqual(entry["candidate"], cand(text, scope))
            self.save(entry, store=s)
            self.expect(s, {**REST, "m": text})
            put(s, rec(reject(text, scope)))
            self.expect(s, REST, "rejected")

    def test_f1_damaged_copies_are_ignored_beside_the_original(self):
        put(self.s, DEL)
        (self.s.folder / item(DEL).name.replace(EXT, " (conflicted copy)" + EXT)).write_bytes(b"x")
        self.expect(self.s, REST)

    def test_f5_settled_damage_is_complete_again(self):
        put(self.s, DEL, damage=b"x")
        self.values()
        self.save(self.s.outstanding(mem("m"), None, "personal"))
        self.expect(self.s, REST)

    def test_b5_newer_version(self):
        future = records.LATEST_VERSION + 1
        for record, values in ((dict(DEL, version=future), REST), (dict(NEW, version=future, shape="new"), OLD)):
            line = json.dumps(record, sort_keys=True).encode()
            ref_ = ledger.read("x", b"# AIKB record " + line_id(line) + b"\n\n```json\n" + line + b"\n```\n", WS).ref
            s = self.device("b5-" + ref_[:5], ADD, KEEP)
            tags = item(DEL).tags if record["entries"][0]["kind"] == "delete" else []
            (s.folder / file_name(ref_, tags)).write_bytes(b"# AIKB record " + line_id(line) + b"\n\n```json\n" + line + b"\n```\n")
            self.expect(s, values, "newer_version")
            self.save(dismiss(ref_), store=s)
            self.expect(s, OLD)

    def test_r6_erase_from_a_later_version(self):
        """A later erase must tag every memory it affects. Version 4 then withholds, even without the originals."""
        edit = rec(change("replace", "m", "NEWER", ADD))
        erase = {**rec(dismiss(edit)), "version": records.LATEST_VERSION + 1,
                 "entries": [{"kind": "erase", "record": item(edit).ref}]}
        line = json.dumps(erase, sort_keys=True).encode()
        raw = b"# AIKB record " + line_id(line) + b"\n\n```json\n" + line + b"\n```\n"
        (self.s.folder / file_name(line_id(line).decode(), item(edit).tags)).write_bytes(raw)
        self.expect(self.s, REST, "newer_version")
        with self.assertRaises(ValueError):
            self.save({"kind": "erase", "record": item(edit).ref, "entries": []})

    def test_n9_lost_files_can_be_put_back(self):
        put(self.s, DEL)
        self.values()
        path(self.s, DEL).unlink()
        path(self.s, KEEP).unlink()
        self.assertEqual((self.values(), self.codes()), ({}, {"missing_file"}))
        self.assertEqual(set(self.s.repair()), {item(DEL).ref, item(KEEP).ref})
        self.expect(self.s, REST)
        path(self.s, DEL).write_bytes(b"")
        self.assertEqual((self.s.repair(), self.s.repair()), ([item(DEL).ref], []))
        shutil.rmtree(self.s.folder)
        self.assertEqual((self.values(), self.codes()), ({}, {"records_folder_unavailable"}))
        self.assertEqual(len(self.s.repair()), 3)
        self.expect(self.s, REST)

    def test_s3_workspace_file(self):
        other = workspace_file("z" * 26)
        for raw in (other, b"<<<<<<< conflict", None):
            self.values()
            (self.s.folder / WORKSPACE).unlink() if raw is None else (self.s.folder / WORKSPACE).write_bytes(raw)
            self.assertEqual((self.values(), self.codes()), (OLD, {"workspace_mismatch"}))
            self.assertEqual((self.values(self.again(new=True)), self.codes(self.again(new=True))), ({}, {"workspace_mismatch"}))
            self.s.adopt_workspace()
            self.expect(self.s, OLD)
        foreign = {**NEW, "workspace": "z" * 26}
        (self.s.folder / read("", encode(foreign), "z" * 26).name).write_bytes(encode(foreign))
        self.expect(self.s, OLD, notices=["other_workspace"])

    def test_new_workspace(self):
        root = self.empty("fresh")
        p = child("from aikb_app.storage import ledger\nledger.write_files = lambda files: os._exit(42)\nStore.create(sys.argv[1], sys.argv[2])", root, self.base / "fresh-state")
        p.communicate()
        self.assertEqual((p.returncode, self.codes(Store(root, self.base / "fresh-state"))), (42, {"records_folder_unavailable"}))
        s = Store.create(root, self.base / "fresh-state")
        with self.assertRaisesRegex(ValueError, "already has records"):
            Store.create(root, self.base / "fresh-state")
        linked = self.empty("linked")
        with patch.object(ledger, "is_link", lambda p: p == linked / DIR), patch("os.rmdir", side_effect=AssertionError("removed a link")):
            with self.assertRaisesRegex(ValueError, "already has records"):  # Windows would detach a junction here
                Store.create(linked, self.base / "linked-state")
        self.assertEqual(s.recall(ALL), Answer({}, True))
        self.save(add("x", "1"), store=s)
        self.expect(s, {"x": "1"})
        nothing = Store(self.empty("nothing"), self.base / "nothing-state")
        self.assertEqual(self.codes(nothing), {"records_folder_unavailable"})
        with self.assertRaisesRegex(ValueError, "cannot be changed"):
            self.save(add("x", "1"), store=nothing)

    def test_n8_damaged_history(self):
        lost = {"garbage": lambda p: p.write_bytes(os.urandom(8192)), "deleted": lambda p: p.unlink(),
                "truncated": lambda p: p.write_bytes(p.read_bytes()[:5000]), "empty": lambda p: p.write_bytes(b""),
                "schema": sql("DROP TABLE commits"), "middle": lambda p: p.write_bytes(p.read_bytes()[:8192] + b"x" * (p.stat().st_size - 8192))}
        for name, damage in lost.items():
            with self.subTest(name):
                s = self.device(name, ADD, KEEP, DEL, *(rec(add(f"b{i}", "v", scope="bulk")) for i in range(100)))
                self.values(s)
                path(s, DEL).unlink()  # only the database still knows of the withdrawal
                damage(s.state)
                s = self.again(s)
                self.assertEqual((self.values(s), self.codes(s)), ({}, {"history_lost"}))
                self.save(add("q", "Q"), store=s)  # saving goes on
                self.assertEqual((self.values(s), self.codes(s)), ({}, {"history_lost"}))
                with self.assertRaisesRegex(ValueError, "lost history"):
                    s.backup(self.empty("bk-" + name))
                put(s, DEL)
                s.accept_lost_history()
                self.assertEqual((self.values(s), self.codes(s)), ({"keep": "K", "q": "Q"}, set()))

    def test_trial_keeps_damaged_copies(self):
        put(self.s, DEL, damage=b"x")
        before = self.s.recall(ALL)
        marks = set(self.s.index.active)
        self.assertEqual(self.s.affected(DEL), {mem("m"): (OPEN, None)})
        self.assertEqual((self.s.recall(ALL), self.s.index.active), (before, marks))

    def test_a_save_is_one_transaction(self):
        """A commit halfway would let another writer in between looking and saving, and its rows would be skipped."""
        self.values()
        put(self.s, NEW)
        seen = []
        def step(phase):
            db = sqlite3.connect(self.s.state)
            seen.append(db.execute("SELECT count(*) FROM records").fetchone()[0])
            db.close()
        self.s.save(rec(add("x", "1")), step)
        self.assertEqual(seen, [2, 2, 2])

    def test_f4_every_kind_of_database_damage(self):
        gone, kept = item(DEL).ref, item(KEEP).ref
        def loose(statement):  # what no statement could do to a healthy database
            def run(state):
                db = sqlite3.connect(state)
                db.execute("PRAGMA writable_schema=ON")
                db.execute("UPDATE sqlite_master SET sql=replace(sql, ' NOT NULL', '')")
                db.commit()
                db.close()
                sql(statement)(state)
            return run
        def fewer_rows(state):  # the cell count of the page that holds the newest rows
            raw = bytearray(state.read_bytes())
            page = 4096 * (raw.rindex(b"# AIKB record") // 4096)
            self.assertIn(raw[page], (10, 13))
            raw[page + 3:page + 5] = (1).to_bytes(2, "big")
            state.write_bytes(raw)
        def schema(state):  # SQLite then quotes bytes in its error message that Python cannot decode
            raw = state.read_bytes()
            self.assertIn(b"sqlite_autoindex_meta", raw)
            state.write_bytes(raw.replace(b"sqlite_autoindex_meta", b"sqli\xf4e_autoindex_meta"))
        kinds = {"schema not UTF-8": schema, "no name": loose(f"UPDATE records SET name=NULL, raw=x'00' WHERE ref='{kept}'"),
                 "name not UTF-8": sql(f"UPDATE records SET name=CAST(x'ff61' AS TEXT) WHERE ref='{kept}'"),
                 "text for bytes": sql(f"UPDATE records SET raw='x' WHERE ref='{kept}'"),
                 "meta not UTF-8": sql("UPDATE meta SET value=CAST(x'ff' AS TEXT) WHERE key='signature'"),
                 "meta not JSON": sql("UPDATE meta SET value='[' WHERE key='lacking'"),
                 "meta of another kind": sql("UPDATE meta SET value='[1]' WHERE key='lacking'"),
                 "meta with wrong values": sql("""UPDATE meta SET value='{"a": [1]}' WHERE key='lacking'"""),
                 "other workspace": sql("UPDATE meta SET value='zzzzzzzzzzzzzzzzzzzzzzzzzz' WHERE key='workspace'"),
                 "fewer rows": fewer_rows}
        for name, harm in kinds.items():
            for first in ("recall", "save", "repair", "accept"):
                with self.subTest(name, first=first):
                    s = self.device("f4-" + os.urandom(4).hex(), ADD, KEEP, DEL)
                    self.values(s)
                    path(s, DEL).unlink()  # only the database still knows
                    harm(s.state)
                    s = self.again(s)
                    {"recall": lambda: None, "save": lambda: self.save(add("q", "Q"), store=s), "repair": s.repair,
                     "accept": s.accept_lost_history}[first]()
                    if first != "accept":
                        self.assertEqual((self.values(s), self.codes(s)), ({}, {"history_lost"}))
                        s.accept_lost_history()
                    self.assertEqual((self.values(s).get("keep"), self.codes(s)), ("K", set()))

    def test_f4_damage_under_a_running_process(self):
        s = self.device("running", ADD, KEEP, DEL, *(rec(add(f"b{i}", "v", scope="bulk")) for i in range(60)))
        self.values(s)
        path(s, DEL).unlink()
        self.values(s)
        db = sqlite3.connect(s.state)  # damage only what a save needs and a recall does not
        [[page]] = db.execute("SELECT rootpage FROM sqlite_master WHERE name='sqlite_autoindex_records_1'")
        db.close()
        raw = bytearray(s.state.read_bytes())
        raw[4096 * (page - 1):4096 * page] = b"\xff" * 4096
        s.state.write_bytes(raw)
        self.assertEqual(self.save(add("x", "1"), store=s) in {split_name(n)[0] for n in os.listdir(s.folder)}, True)
        for x in (s, self.again(s)):
            self.assertEqual((self.values(x), self.codes(x)), ({}, {"history_lost"}))
        s.accept_lost_history()
        self.assertEqual(self.values(s)["x"], "1")

    def test_f4_random_database_damage(self):
        s, rng = self.device("flips", ADD, KEEP, DEL, *(rec(add(f"b{i}", "v", scope="bulk")) for i in range(40))), random.Random(4)
        self.values(s)
        path(s, DEL).unlink()
        good, seen = s.state.read_bytes(), set()
        for i in range(400):
            for p in s.local.iterdir():
                p.unlink()
            raw, at = bytearray(good), rng.randrange(len(good))
            if i % 4 == 0:
                raw[at] ^= 1 << rng.randrange(8)
            elif i % 4 == 1:
                at = at // 4096 * 4096 + rng.randrange(1, 9)  # a page header
                raw[at] ^= 1 << rng.randrange(8)
            elif i % 4 == 2:
                raw[at:at + 512] = bytes(len(raw[at:at + 512]))
            else:
                del raw[at:]
            s.state.write_bytes(raw)
            s.lock.touch()
            a = self.again(s).recall(ALL)
            self.assertNotIn(mem("m"), a.values, i)
            self.assertTrue(a.reasons or a.values.get(mem("keep")) == "K", i)
            if a.reasons:
                x = self.again(s)
                x.accept_lost_history()
                x.repair()
                self.assertEqual(self.values(x).get("keep"), "K", i)
            seen.update(r.code for r in a.reasons)
        self.assertIn("history_lost", seen)

    def test_n8_one_damaged_row(self):
        put(self.s, DEL)
        self.values()
        harm = sql(f"UPDATE records SET raw=x'00' WHERE ref='{item(DEL).ref}'")
        harm(self.s.state)
        self.assertEqual((self.values(self.again()), self.codes(self.again())), (REST, set()))  # the file heals it
        harm(self.s.state)
        path(self.s, DEL).unlink()
        self.assertEqual((self.values(self.again()), self.codes(self.again())), (REST, {"damaged_record"}))


def line_id(line):
    return b32(line, 26).encode()


class Backups(Case):
    def round(self, store=None, change=None, **k):
        self.n = getattr(self, "n", 0) + 1
        source, target = self.empty(f"bk{self.n}"), self.empty(f"out{self.n}")
        manifest = (store or self.s).backup(source)
        if change:
            change(source)
        self.extra = restore(source, target, **k)
        return Store(target, self.base / f"out{self.n}-state"), manifest

    def test_plain(self):
        put(self.s, DEL, NEW)
        out, manifest = self.round()
        self.expect(out, DONE)
        self.assertEqual({r["state"] for r in manifest["records"]}, {"active"})
        with self.assertRaisesRegex(ValueError, "already has records"):
            restore(self.base / "bk1", out.root)
        with self.assertRaisesRegex(ValueError, "empty directory"):
            self.s.backup(self.base / "bk1")

    def test_c2_f4_held_records_stay_held_everywhere(self):
        """Unmerged edits, additions and withdrawals survive a backup without taking effect, also after a push."""
        git(self.s.root, "init")
        commit(self.s.root)
        git(self.s.root, "checkout", "-b", "theirs")
        edit = rec(change("replace", "keep", "K2", KEEP))
        put(self.s, DEL, NEW, edit)
        commit(self.s.root)
        git(self.s.root, "checkout", "main")
        git(self.base, "clone", "--branch", "main", self.s.root.as_uri(), "b")
        b = Store(self.base / "b", self.base / "b-state")
        self.expect(b, {}, "waiting_for_merge")
        out, manifest = self.round(b)
        self.assertEqual(sorted(r["state"] for r in manifest["records"]), ["active"] * 2 + ["held"] * 3)
        self.expect(out, {}, "waiting_for_merge")
        git(out.root, "init")
        commit(out.root)
        git(self.base, "clone", out.root.as_uri(), "c")
        c = Store(self.base / "c", self.base / "c-state")
        self.expect(c, {}, "waiting_for_merge")
        c.accept(item(DEL).ref, item(NEW).ref)
        self.assertEqual((self.values(c), self.codes(c)), ({"new": "N"}, {"waiting_for_merge"}))
        self.save(dismiss(edit), store=c)
        self.assertEqual(list((c.folder / HELD).iterdir()), [])
        self.expect(c, DONE)
        twice, _ = self.round(out)
        self.expect(twice, {}, "waiting_for_merge")

    def test_s6_lost_record_and_ignored_copy(self):
        put(self.s, DEL, NEW)
        (self.s.folder / item(DEL).name.replace(EXT, " 2" + EXT)).write_bytes(b"x")
        self.values()
        path(self.s, NEW).unlink()
        self.assertEqual(self.codes(), {"missing_file"})
        out, _ = self.round()
        self.expect(out, REST, "waiting_for_merge")

    def test_r5_text_damaged_on_disk_is_backed_up_whole(self):
        self.values()
        path(self.s, KEEP).write_bytes(b"corrupt")
        self.assertEqual(self.values(), OLD)
        self.expect(self.round()[0], OLD)
        path(self.s, ADD).unlink()
        out, _ = self.round()
        self.expect(out, REST, "waiting_for_merge")
        out.accept(item(ADD).ref)
        self.expect(out, OLD)

    def test_damage_travels(self):
        put(self.s, DEL, damage=b"x")
        put(self.s, NEW, damage=b"y")
        (self.s.folder / ("odd one" + EXT)).write_bytes(b"z")
        self.values()
        out, manifest = self.round()
        self.expect(out, REST, "damaged_record")
        self.assertEqual({r["id"] for r in manifest["records"] if r["state"] == "damaged"}, set(out.index.flawed or self.fill(out)))
        twice, manifest2 = self.round(out)
        self.assertEqual(manifest, manifest2)
        put(out, DEL)  # the damaged file's own name survived, so the intact record replaces it
        self.expect(out, REST, "damaged_record")
        self.assertEqual(len(out.index.flawed or self.fill(out)), 2)

    def fill(self, store):
        self.values(store)
        return store.index.flawed

    def test_f3_content_that_is_gone(self):
        put(self.s, DEL, damage=b"")
        self.values()
        path(self.s, DEL).unlink()
        sql("UPDATE records SET raw=NULL WHERE ref LIKE 'x-%'")(self.s.state)
        s = self.again()
        out, manifest = self.round(s)
        [row] = [r for r in manifest["records"] if r["state"] == "damaged"]
        self.assertNotIn("path", row)
        self.expect(out, REST, "damaged_record")

    def test_w3_altered_backup(self):
        put(self.s, DEL, NEW)
        victims = {"missing": lambda p: p.unlink(), "altered": lambda p: p.write_bytes(p.read_bytes() + b"\n"),
                   "swapped": lambda p: p.write_bytes(encode(rec(add("z", "Z"))))}
        for name, harm in victims.items():
            for record, values in ((DEL, DONE), (NEW, REST)):
                with self.subTest(name):
                    change_ = lambda source: harm(source / DIR / item(record).name)
                    with self.assertRaises(BackupDiffers) as e:
                        self.round(change=change_)
                    self.assertEqual(e.exception.ids, [item(record).ref])
                    self.expect(self.round(change=change_, accept_damage=True)[0], values, "damaged_record")
        def extra(source):
            (source / DIR / ".DS_Store").write_bytes(b"x")
            put(self.device("spare"), DEL)
            (source / DIR / "extra").write_bytes(encode(rec(add("z", "Z"))))
        self.expect(self.round(change=extra)[0], DONE)
        self.assertEqual(self.extra, [".DS_Store", "extra"])

    def test_r5_checksum_covers_damaged_files(self):
        """An x- name survives further damage, so only the checksum can notice it."""
        (self.s.folder / ("odd" + EXT)).write_bytes(b"one")
        self.values()
        def harm(source):
            [p] = (source / DIR).glob("x-*")
            p.write_bytes(b"two")
        with self.assertRaises(BackupDiffers):
            self.round(change=harm)

    def test_c3_fetched_names_never_become_paths(self):
        git(self.s.root, "init")
        commit(self.s.root)
        (self.s.root / "x").write_bytes(b"not a record")
        blob = git(self.s.root, "hash-object", "-w", "x").stdout.strip()
        name = "a\\..\\..\\escaped." + "-".join(item(DEL).tags) + EXT
        def tree(line):
            return subprocess.run(["git", "mktree"], input=line.encode(), cwd=self.s.root, capture_output=True, check=True).stdout.decode().strip()
        top = tree(f"040000 tree {tree(f'100644 blob {blob}' + chr(9) + name + chr(10))}\t{DIR}\n")
        git(self.s.root, "update-ref", "refs/remotes/o/x", git(self.s.root, "commit-tree", "-m", "x", top).stdout.strip())
        self.expect(self.s, REST, "damaged_record")
        self.expect(self.round()[0], REST, "damaged_record")
        self.assertEqual([p.name for p in self.base.rglob("*escaped*")], [])

    def test_c3_names_never_become_paths(self):
        self.assertEqual(read("a/../../escaped" + EXT, b"no", WS).name.count("/"), 0)
        self.assertEqual(read("a\\..\\escaped." + "-".join(item(DEL).tags) + EXT, b"no", WS).name.count("\\"), 0)
        for path_ in ("../../escaped" + EXT, "held/../../escaped" + EXT, "/etc/x" + EXT, "..\\x" + EXT, HELD + "/" + HELD + "/x" + EXT, 5):
            def forge(source):
                m = json.loads((source / "manifest.json").read_text())
                m["records"][0]["path"] = path_
                (source / "manifest.json").write_bytes(json.dumps(m).encode("utf-8"))
            with self.assertRaisesRegex(ValueError, "manifest is damaged"):
                self.round(change=forge)
        for harm in (lambda m: m.pop("records"), lambda m: m["records"][0].update(id="../x"), lambda m: m["records"][0].update(tags=["/"]),
                     lambda m: m.update(version=9), lambda m: m.update(workspace="../x"), lambda m: m.update(records=[5])):
            def forge(source):
                m = json.loads((source / "manifest.json").read_text())
                harm(m)
                (source / "manifest.json").write_bytes(json.dumps(m).encode("utf-8"))
            with self.assertRaises(ValueError):
                self.round(change=forge)
        self.assertEqual([p.name for p in self.base.rglob("*escaped*")], [])

    @unittest.skipUnless(LINKS, "links need rights on Windows")
    def test_c3_links_in_a_backup(self):
        secret = self.base / "secret"
        secret.write_bytes(encode(KEEP))
        def link(source):
            target = source / DIR / item(KEEP).name
            target.unlink()
            target.symlink_to(secret)
        with self.assertRaises(BackupDiffers):
            self.round(change=link)
        put(self.s, NEW, folder=HELD)
        def link_folder(name):
            def change_(source):
                real = source / name
                real.rename(source / "real")
                real.symlink_to(source / "real")
            return change_
        for name, lost in ((DIR, {ADD["nonce"], KEEP["nonce"], NEW["nonce"]}), (f"{DIR}/{HELD}", {NEW["nonce"]})):
            with self.assertRaises(BackupDiffers) as e:
                self.round(change=link_folder(name))
            self.assertEqual(set(e.exception.ids), {item(r).ref for r in (ADD, KEEP, NEW) if r["nonce"] in lost})

    def test_f1_held_dismissal_of_damage_has_no_effect_yet(self):
        git(self.s.root, "init")
        put(self.s, DEL, damage=b"cut")
        self.values()
        commit(self.s.root)
        git(self.base, "clone", self.s.root.as_uri(), "x")
        x = Store(self.base / "x", self.base / "x-state")
        self.values(x)
        [flaw] = x.index.flawed
        self.save(dismiss(flaw), store=x)
        self.expect(x, OLD)
        commit(x.root)
        git(self.s.root, "fetch", x.root.as_uri(), "HEAD")
        self.expect(self.s, REST, "waiting_for_merge")
        out, _ = self.round()
        self.expect(out, REST, "waiting_for_merge")
        out.accept(*out.index.held - {flaw})
        self.expect(out, OLD)
        git(self.s.root, "merge", "FETCH_HEAD")
        self.expect(self.s, OLD)

    def test_f1_held_dismissal_of_an_addition(self):
        put(self.s, NEW, damage=b"cut")
        self.values()
        [flaw] = self.s.index.flawed
        put(self.s, rec(dismiss(flaw)), folder=HELD)
        self.expect(self.s, OLD, "damaged_record")

    def test_b3_interrupted_restore(self):
        put(self.s, DEL)
        source, target = self.empty("bk"), self.empty("target")
        self.s.backup(source)
        for stop in ("write_files", "os.rename"):
            p = child("from aikb_app.storage import ledger\nreal = ledger.write_files\ndef die(*a):\n real(*a) if sys.argv[3] == 'write_files' else None\n os._exit(42)\n"
                      "if sys.argv[3] == 'os.rename': os.rename = die\nelse: ledger.write_files = die\nrestore(sys.argv[1], sys.argv[2])",
                      source, target, stop)
            p.communicate()
            self.assertEqual(p.returncode, 42)
            self.assertTrue((target / (DIR + ".partial")).is_dir())
            s = Store(target, self.base / ("local-" + stop))
            self.assertEqual(s.recall(ALL), Answer({}, False, (Reason("records_folder_unavailable"),)))
            (target / DIR).mkdir()
            self.assertEqual(self.codes(s), {"records_folder_unavailable"})
            (target / DIR).rmdir()
        restore(source, target)
        self.expect(Store(target, self.base / "local"), REST)
        self.assertEqual(sorted(p.name for p in target.iterdir()), [".gitattributes", DIR])


class Git(Case):
    """b has recalled once; a then withdraws `m`, adds `new` and pushes."""
    WAIT = (REST, "waiting_for_merge")

    def setUp(self):
        super().setUp()
        self.world("w")

    def world(self, name, sub="", *clone):
        base = self.empty(name)
        git(base, "init", "-q", "--bare", "o")
        self.o, self.a, self.b = base / "o", base / "a", base / "b"
        git(base, "clone", "-q", "o", "a")
        self.sa = Store(self.a / sub, base / "sa")
        put(self.sa, ADD, KEEP)
        (self.sa.folder / WORKSPACE).write_bytes(workspace_file(WS))
        (self.a / "note").write_bytes(b"0\n")
        commit(self.a)
        git(self.a, "push", "-qu", "origin", "HEAD:main")
        git(base, "clone", "-q", *clone, self.o.as_uri(), "b")
        self.sb = Store(self.b / sub, base / "sb")
        self.assertEqual((self.values(self.sb), self.codes(self.sb)), (OLD, set()))

    def withdraw(self, *push):
        put(self.sa, DEL, NEW)
        (self.a / "note").write_bytes(b"theirs\n")
        commit(self.a)
        git(self.a, *(push or ("push", "-q", "origin", "HEAD:main")))

    def waits(self, store=None):
        self.expect(store or self.sb, *self.WAIT, notices=["waiting_addition"])

    def test_b1_refused_conflicted_and_aborted_pulls(self):
        self.withdraw()
        (self.b / "note").write_bytes(b"unsaved")
        self.assertTrue(git(self.b, "pull", "--no-rebase", check=False).returncode)
        self.waits()
        (self.b / "note").write_bytes(b"mine")
        commit(self.b)
        self.assertTrue(git(self.b, "pull", "--ff-only", check=False).returncode)
        self.waits()
        self.assertTrue(git(self.b, "pull", "--no-rebase", check=False).returncode)
        self.expect(self.sb, DONE)  # conflicted, but the records are in the folder
        git(self.b, "merge", "--abort")
        self.expect(self.sb, REST, "missing_file", new=False)
        self.waits(self.again(self.sb, new=True))
        git(self.b, "pull", "--no-rebase", check=False)
        (self.b / "note").write_bytes(b"both")
        commit(self.b)
        self.expect(self.sb, DONE)

    def test_b1_fetches_by_hand(self):
        self.withdraw()
        git(self.b, "fetch", "-q")
        self.waits()
        git(self.b, "pack-refs", "--all", "--prune")
        self.waits()
        self.save(add("x", "1"), store=self.sb)  # saving goes on
        self.assertEqual(self.values(self.sb), {**REST, "x": "1"})

    def test_details_and_scopes_before_merge(self):
        move = rec(change("resolve", "m", "remote", ADD, scope="work/private"))
        put(self.sa, move, rec(reject("remote", "work/private")))
        commit(self.a)
        git(self.a, "push", "-q", "origin", "HEAD:main")
        git(self.b, "fetch", "-q")
        details = self.sb.details(mem("m"))
        self.assertEqual(details["tips"], [ref(move)])
        self.assertEqual(details["active_tips"], [ref(ADD)])
        self.assertIn("waiting_for_merge", details["reasons"])
        self.assertIsNone(details["value"])
        self.assertEqual({h["entry"]["value"] for h in details["history"]}, {"SECRET", "remote"})
        self.assertEqual(self.sb.scopes(), ["personal", "work/private"])
        self.assertTrue(self.sb.contains_rejected("remote", "work/private"))
        self.assertEqual(self.sb.recall(["work/unknown"]), self.sb.recall(["work"]))
        git(self.b, "merge", "--ff-only", "origin/main")
        self.assertEqual(self.sb.details(mem("m"))["value"], "remote")

    def test_details_unread_fetch(self):
        (self.b / ".git/refs/remotes/origin/zz").write_bytes(b"1" * 40 + b"\n")
        details = self.sb.details(mem("m"))
        self.assertIsNone(details["value"])
        self.assertEqual(details["reasons"], ["unread_fetch"])
        self.assertEqual(details["reasons"], [r.code for r in self.sb.recall(ALL).reasons])
        self.assertIn(ref(ADD), {h["revision"] for h in details["history"]})

    def test_details_unmerged_rejection_dismissal(self):
        added = rec(add("x", "tea", candidate=cand("tea")))
        rejection = rec(reject("tea"))
        put(self.sa, added, rejection)
        commit(self.a)
        git(self.a, "push", "-q", "origin", "HEAD:main")
        git(self.b, "pull", "--ff-only")
        self.assertNotIn(mem("x"), self.sb.recall(ALL).values)
        dismissal = rec(dismiss(rejection))
        put(self.sa, dismissal)
        commit(self.a)
        git(self.a, "push", "-q", "origin", "HEAD:main")
        git(self.b, "fetch", "-q")
        details = self.sb.details(mem("x"))
        history = {h["revision"]: h for h in details["history"]}
        self.assertIsNone(details["value"])
        self.assertEqual(details["reasons"], ["waiting_for_merge"])
        self.assertFalse(history[ref(rejection)]["dismissed"])
        self.assertFalse(history[ref(dismissal)]["active"])
        git(self.b, "merge", "--ff-only", "origin/main")
        details = self.sb.details(mem("x"))
        self.assertEqual(details["value"], "tea")
        self.assertTrue(next(h for h in details["history"] if h["revision"] == ref(rejection))["dismissed"])

    def test_b1_fetch_by_url_and_second_remote(self):
        self.withdraw()
        git(self.b, "fetch", "-q", self.o.as_uri(), "main")
        self.waits()
        git(self.b, "fetch", "-q", self.o.as_uri(), "main~0", check=False)
        self.assertEqual(self.values(self.sb), REST)
        self.world("two")
        git(self.base, "init", "-q", "--bare", "o2")
        self.withdraw("push", "-q", "../../o2", "HEAD:refs/heads/work/x")
        git(self.b, "remote", "add", "second", (self.base / "o2").as_uri())
        git(self.b, "fetch", "-q", "--all")
        self.waits()

    def test_b1_only_a_remote_tracking_ref(self):
        self.withdraw()
        git(self.b, "fetch", "-q")
        (self.b / ".git/FETCH_HEAD").write_bytes(b"")
        self.waits()

    def test_signature_is_checked_again_after_the_scan(self):
        self.withdraw()
        real, scans = Store._scan, []
        def scan(s):
            scans.append(1)
            if len(scans) == 1:
                git(self.b, "fetch", "-q")
            return real(s)
        with patch.object(Store, "_scan", scan):
            self.assertEqual(self.values(self.sb), REST)
        self.assertEqual(len(scans), 2)
        def restless(s):
            git(self.b, "update-ref", f"refs/remotes/origin/n{len(scans)}", "HEAD")
            scans.append(1)
            return real(s)
        with patch.object(Store, "_scan", restless):
            self.assertEqual(self.sb.recall(ALL), Answer({}, False, (Reason("busy"),)))
        self.assertEqual((len(scans), self.values(self.sb)), (6, REST))

    def test_b1_worktrees(self):
        git(self.b, "worktree", "add", "-q", "-b", "wt", "../wt")
        linked = Store(self.b.parent / "wt", self.base / "linked")
        self.assertEqual(self.values(linked), OLD)
        self.withdraw()
        git(self.b.parent / "wt", "fetch", "-q", self.o.as_uri(), "main")
        self.waits(linked)
        self.waits()

    def test_w4_detached_head_in_another_worktree(self):
        git(self.b, "worktree", "add", "-q", "--detach", "../wt")
        other = Store(self.b.parent / "wt", self.base / "other")
        put(other, DEL, NEW)
        commit(other.root)
        self.waits()

    def test_b1_shallow_and_subfolder(self):
        self.world("shallow", "", "--depth", "1")
        self.withdraw()
        git(self.b, "fetch", "-q", "--depth", "1")
        self.waits()
        self.world("sub", "notes/ws")
        self.withdraw()
        git(self.b, "fetch", "-q")
        self.waits()

    def test_b1_merge_that_dropped_the_records(self):
        self.withdraw()
        git(self.b, "fetch", "-q")
        git(self.b, "merge", "-q", "-s", "ours", "origin/main")
        self.waits()
        self.sb.accept(item(DEL).ref, item(NEW).ref)
        self.expect(self.sb, DONE)

    def test_remote_rewound_after_a_recall(self):
        self.withdraw()
        git(self.b, "fetch", "-q")
        self.values(self.sb)
        git(self.a, "push", "-qf", "origin", "HEAD~1:main")
        git(self.b, "fetch", "-q")
        self.assertEqual(self.values(self.sb), REST)

    def test_s4_ref_that_names_a_file(self):
        blob = git(self.b, "hash-object", "-w", "note").stdout.strip()
        git(self.b, "tag", "pubkey", blob)
        git(self.b, "tag", "-am", "x", "ann", "pubkey")
        git(self.b, "push", "-q", "origin", "ann")
        git(self.b, "fetch", "-q", self.o.as_uri(), "tag", "ann")
        self.assertIn("ann", (self.b / ".git/FETCH_HEAD").read_text())
        self.expect(self.sb, OLD)

    def test_stale_local_branches_and_tags_hold_nothing_on_a_new_device(self):
        git(self.b, "checkout", "-qb", "old")
        put(self.sb, rec(change("replace", "m", "EXPERIMENT", ADD)))
        commit(self.b)
        git(self.b, "tag", "v0")
        git(self.b, "checkout", "-q", "main")
        self.assertEqual(self.values(self.again(self.sb, new=True)), OLD)

    def test_s2_unfinished_checkout(self):
        put(self.sb, NEW)
        commit(self.b)
        path(self.sb, NEW).unlink()
        self.expect(self.sb, OLD, "missing_file")

    def test_r4_object_that_becomes_readable(self):
        """No ref changes when a missing object returns, so an incomplete commit is read again on every recall."""
        self.withdraw()
        git(self.b, "config", "transfer.unpackLimit", "10000")
        git(self.b, "config", "fetch.unpackLimit", "10000")
        git(self.b, "fetch", "-q")
        oid = git(self.b, "rev-parse", f"origin/main:{DIR}/{item(DEL).name}").stdout.strip()
        blob = self.b / ".git/objects" / oid[:2] / oid[2:]
        raw = blob.read_bytes()
        blob.chmod(0o600)
        blob.unlink()
        for s in (self.sb, self.again(self.sb), self.again(self.sb, new=True)):
            self.assertEqual((self.values(s), self.codes(s)), (REST, {"unreadable_record"}))
        blob.write_bytes(raw)
        self.waits()
        self.assertEqual(self.sb.index.flawed, {})
        with patch.object(ledger.Tips, "_git", side_effect=AssertionError("Git ran although nothing changed")):
            self.values(self.sb)
            self.values(self.again(self.sb))

    def test_partial_clone_never_uses_the_network(self):
        git(self.o, "config", "uploadpack.allowFilter", "true")
        git(self.base, "clone", "-q", "--filter=blob:none", self.o.as_uri(), "p")
        p = Store(self.base / "p", self.base / "sp")
        self.assertEqual(self.values(p), OLD)
        self.withdraw()
        git(p.root, "fetch", "-q")
        self.assertEqual((self.values(p), self.codes(p)), (REST, {"unreadable_record"}))
        real = ledger.Tips._git
        def older(s, *args, **k):  # up to Git 2.39 at least, one missing object ends the whole batch
            out = real(s, *args, **k)
            if args[:2] == ("cat-file", "--batch") and b" missing\n" in out:
                raise ledger.GitTrouble("fatal")
            return out
        with patch.object(ledger.Tips, "_git", older):
            for s in (p, self.again(p, new=True)):
                self.assertEqual((self.values(s), self.codes(s)), (REST, {"unreadable_record"}))
        git(p.root, "pull", "-q")
        self.expect(p, DONE)

    def test_c1_late_version_by_fetch(self):
        put(self.sb, rec(add("x", "one")), rec(add("x", "two")))
        self.save(self.sb.outstanding(mem("x"), "chosen", "personal"), store=self.sb)
        put(self.sa, rec(add("x", "three")))
        commit(self.a)
        git(self.a, "push", "-q", "origin", "HEAD:main")
        self.expect(self.sb, {**OLD, "x": "chosen"})
        git(self.b, "fetch", "-q")
        self.expect(self.sb, OLD, "disputed", "waiting_for_merge")

    def test_s3_nothing_counts_as_read_under_a_wrong_workspace(self):
        self.withdraw()
        git(self.b, "fetch", "-q")
        for folder in ("full", "empty"):
            if folder == "empty":
                for p in self.sb.folder.glob("*" + EXT):
                    p.unlink()
            (self.sb.folder / WORKSPACE).write_bytes(workspace_file("z" * 26))
            s = self.again(self.sb, new=True)
            self.assertEqual((self.values(s), self.codes(s)), ({}, {"workspace_mismatch"}))
            (self.sb.folder / WORKSPACE).write_bytes(workspace_file(WS))
            for x in (s, self.again(s)):
                values = self.values(x)
                self.assertNotIn("m", values)
                self.assertEqual(folder == "full", "keep" in values)

    def test_f2_interrupted_checkout_of_a_partial_clone(self):
        git(self.o, "config", "uploadpack.allowFilter", "true")
        put(self.sa, NEW)
        commit(self.a)
        git(self.a, "push", "-q", "origin", "HEAD:main")
        git(self.base, "clone", "-q", "--filter=blob:none", "--no-checkout", self.o.as_uri(), "p")
        others = [n for n in git(self.base / "p", "ls-tree", "-r", "--name-only", "HEAD").stdout.split() if item(NEW).ref not in n]
        git(self.base / "p", "checkout", "-q", "HEAD", "--", *others)
        p = Store(self.base / "p", self.base / "sp")
        self.expect(p, OLD, "missing_file")
        git(p.root, "cat-file", "-p", f"HEAD:{DIR}/{item(NEW).name}")  # downloads it
        self.expect(p, OLD, "missing_file")
        git(p.root, "checkout", "-q", "HEAD", "--", ".")
        self.expect(p, {**OLD, "new": "N"})

    def test_f2_damaged_addition_missing_from_the_folder(self):
        for name in (item(NEW).name, "copy of " + item(NEW).name, "odd" + EXT):
            with self.subTest(name):
                self.world("f2-" + os.urandom(3).hex())
                (self.sa.folder / name).write_bytes(b"cut")
                commit(self.a)
                git(self.a, "push", "-q", "origin", "HEAD:main")
                git(self.b, "fetch", "-q")
                self.expect(self.sb, OLD)  # nothing shows that it is more than a damaged addition elsewhere
                git(self.b, "merge", "-q", "origin/main")
                self.expect(self.sb, OLD, "damaged_record")
                (self.sb.folder / name).unlink()
                self.expect(self.sb, OLD, "missing_file")
                if name != "odd" + EXT:
                    put(self.sb, NEW)
                    self.expect(self.sb, {**OLD, "new": "N"})
                    path(self.sb, NEW).unlink()
                commit(self.b)  # a deliberate removal
                self.assertEqual(self.codes(self.again(self.sb, new=True)), set())

    def test_git_that_cannot_be_read(self):
        self.withdraw()
        git(self.b, "fetch", "-q")
        nothing = Answer({}, False, (Reason("unread_fetch"),))
        with patch.dict(os.environ, {"PATH": ""}):
            self.assertEqual(self.sb.recall(ALL), nothing)
            self.assertEqual(self.sb.recall(ALL), nothing)
            with self.assertRaisesRegex(ValueError, "not read"):
                self.sb.backup(self.empty("bk"))
        self.waits()
        with patch.dict(os.environ, {"PATH": ""}):
            self.assertEqual(self.values(self.again(self.sb)), REST)  # nothing new: Git is not needed
        broken = self.b / ".git/refs/remotes/origin/zz"
        broken.write_bytes(b"garbage\n")
        self.assertEqual(self.sb.recall(ALL), nothing)
        broken.write_bytes(b"1" * 40 + b"\n")
        self.assertEqual(self.sb.recall(ALL), nothing)
        self.assertEqual(self.sb.unread_commit, "1" * 40)
        self.sb.skip_commit(self.sb.unread_commit)
        self.assertEqual(self.values(self.sb), REST)

    @unittest.skipIf(os.name == "nt", "process groups")
    def test_n6_killed_fetch(self):
        put(self.sa, *(rec(add(f"x{i}", "v")) for i in range(400)))
        self.withdraw()
        new = git(self.a, "rev-parse", "HEAD").stdout.strip()
        start = time.monotonic()
        shutil.copytree(self.b, self.base / "timed")
        start = time.monotonic()
        git(self.base / "timed", "fetch", "-q")
        full, rng, recorded = time.monotonic() - start, random.Random(3), 0
        for i in range(24):
            root = self.base / f"k{i}"
            shutil.copytree(self.b, root)
            s = Store(root, self.base / f"k{i}-state")
            self.values(s)
            p = subprocess.Popen(["git", "-c", "protocol.file.allow=always", "fetch", "-q", *([self.o.as_uri(), "main"] if i % 2 else [])],
                                 cwd=root, start_new_session=True, stderr=subprocess.DEVNULL)
            time.sleep(full * rng.uniform(.5, 1.2))
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass  # it had ended
            p.wait()
            known = new in git(root, "for-each-ref", check=False).stdout + (
                (root / ".git/FETCH_HEAD").read_text() if (root / ".git/FETCH_HEAD").exists() else "")
            recorded += known
            if known:
                self.assertNotIn("m", self.values(s))
        self.assertGreater(recorded, 0)

    def test_n3_merge_and_reset_while_saving(self):
        many = [rec(add(f"s{i}", "SECRET"), n=f"s{i}") for i in range(40)]
        put(self.sb, *many)
        commit(self.b)
        git(self.b, "checkout", "-qb", "other")
        put(self.sb, *(rec(change("delete", f"s{i}", None, r)) for i, r in enumerate(many)))
        commit(self.b)
        git(self.b, "checkout", "-q", "main")
        secret = lambda s: [m for m, v in s.recall(ALL).values.items() if v == "SECRET" and m != mem("m")]
        for n in range(6):
            s = Store(self.b, self.base / f"l{n}")
            self.assertEqual(len(secret(s)), 40)
            p = subprocess.Popen(["git", "merge", "--ff-only", "-q", "other"], cwd=self.b, stderr=subprocess.DEVNULL)
            i = 0
            while p.poll() is None or not i:
                self.save(add(f"n{n}-{i}", "v", scope="none"), store=s)
                i += 1
            self.assertEqual(secret(s), [])
            git(self.b, "reset", "-q", "--hard", "HEAD@{1}")
            for store in (s, self.again(s)):  # known withdrawals survive the reset, and the caller is told
                self.assertEqual((secret(store), self.codes(store)), ([], {"missing_file"}))
            git(self.b, "clean", "-fdq")

    def test_recall_during_fetch_and_merge(self):
        for n in range(4):
            self.world(f"r{n}")
            tmp = rec(add("tmp", "WITHDRAWN"))
            put(self.sa, *(rec(add(f"x{j}", "v")) for j in range(150)), tmp, rec(change("delete", "tmp", None, tmp)))
            self.withdraw()
            fetched = threading.Event()
            failed = []
            def pull():
                try:
                    git(self.b, "fetch", "-q")
                    fetched.set()
                    git(self.b, "merge", "-q", "--ff-only", "origin/main")
                except subprocess.CalledProcessError as exc:
                    failed.append(exc.stderr)
            t = threading.Thread(target=pull)
            t.start()
            going = True
            while going:
                going, late = t.is_alive(), fetched.is_set()
                values = self.values(self.sb)
                self.assertNotIn("tmp", values)
                self.assertFalse(late and "m" in values)
            t.join()
            self.assertEqual(failed, [])  # reading must never make the person's own Git fail
            self.assertTrue(self.sb.recall(ALL).complete)

    def test_git_can_update_a_branch_that_is_being_read(self, read=read_shared):
        """Windows can refuse this while the file is open in the ordinary way."""
        path = self.a / ".git" / "refs" / "heads" / "moving"
        oids = []
        for n in range(2):
            commit(self.a, str(n))
            oids.append(git(self.a, "rev-parse", "HEAD").stdout.strip())
        git(self.a, "update-ref", "refs/heads/moving", oids[0])
        stop = threading.Event()
        def reader():
            while not stop.is_set():
                with suppress(OSError):
                    read(path)
        thread = threading.Thread(target=reader)
        thread.start()
        try:
            failed = [r.stderr for n in range(40)
                      if (r := git(self.a, "update-ref", "refs/heads/moving", oids[n % 2 - 1], check=False)).returncode]
        finally:
            stop.set()
            thread.join()
        self.assertEqual(failed, [])

    def test_f7_scope_move_across_devices(self):
        move = rec(change("resolve", "m", "SECRET", ADD, scope="work"))
        put(self.sa, move)
        commit(self.a)
        git(self.a, "push", "-q", "origin", "HEAD:main")
        git(self.b, "fetch", "-q")
        for scope in ALL:
            self.assertIn(Reason("waiting_for_merge", mem("m")), self.sb.recall([scope]).reasons)
        git(self.b, "merge", "-q", "origin/main")
        self.assertEqual(self.sb.recall(["personal"]), Answer({mem("keep"): "K"}, True))
        self.assertEqual(self.sb.recall(["work"]), Answer({mem("m"): "SECRET"}, True))

    def test_autocrlf_checkout(self):
        self.withdraw()
        git(self.base, "-c", "core.autocrlf=true", "clone", "-q", self.o.as_uri(), "windows")
        w = Store(self.base / "windows", self.base / "windows-state")
        self.assertIn(b"\r\n", path(w, ADD).read_bytes())
        self.expect(w, DONE)
        self.assertEqual(w.repair(), [])
        w.backup(self.empty("bk"))
        self.assertEqual((self.base / "bk" / DIR / item(ADD).name).read_bytes(), encode(ADD))

    def test_three_devices_with_random_work(self):
        """Every device syncs by plain Git. Nothing a device knew to be withdrawn is shown, and all agree at the end."""
        for seed in range(2):
            rng, base = random.Random(seed), self.empty(f"rand{seed}")
            git(base, "init", "-q", "--bare", "o")
            stores = []
            for d in range(3):
                git(base, "clone", "-q", "o", f"d{d}")
                s = Store(base / f"d{d}", base / f"s{d}")
                if not d:
                    put(s, ADD)
                    (s.folder / WORKSPACE).write_bytes(workspace_file(WS))
                    commit(s.root)
                    git(s.root, "push", "-q", "origin", "HEAD:main")
                stores.append(s)
            written, count = {}, 0
            for step in range(35):
                s = rng.choice(stores)
                a = s.recall(ALL)
                self.assertFalse({r.code for r in a.reasons} - {"disputed", "waiting_for_merge", "rejected"})
                for m, v in a.values.items():  # the author of what is shown had seen every other decision known here
                    shown = {r for r, (x, val, _) in written.items() if x == m and val == v and r in s.index.items}
                    others = {r for r, (x, val, _) in written.items() if x == m and val != v and r in s.index.items}
                    self.assertTrue(all(any(o in written[k][2] for k in shown) for o in others), (seed, step))
                m, roll = rng.choice("xyz"), rng.random()
                count += 1
                if roll < .55:
                    tips = s.tip(mem(m))
                    before = {r for r in s.index.items if r in written and written[r][0] == mem(m)}
                    value = None if tips and rng.random() < .3 else f"v{count}"
                    try:
                        if not tips:
                            r = self.save(add(m, value), store=s)
                        elif mem(m) in a.values:
                            kind = "delete" if value is None else "replace"
                            r = self.save({**change(kind, m, value), "parents": tips}, store=s)
                        else:
                            r = self.save(s.outstanding(mem(m), value, "personal"), store=s)
                        written[r] = mem(m), value, before.union(*(written[b][2] for b in before))
                    except ReviewRequired:
                        self.assertTrue(a.reasons or not a.values.get(mem(m)))
                elif roll < .75:
                    commit(s.root)
                    git(s.root, "fetch", "-q")
                elif s.folder.exists():
                    commit(s.root)
                    git(s.root, "pull", "-q", "--no-rebase", "--allow-unrelated-histories", "origin", "main")
                    git(s.root, "push", "-q", "origin", "HEAD:main", check=False)
            for _ in range(2):
                for s in stores:
                    commit(s.root)
                    git(s.root, "pull", "-q", "--no-rebase", "origin", "main")
                    git(s.root, "push", "-q", "origin", "HEAD:main")
            answers = [s.recall(ALL) for s in (*stores, *(self.again(s, new=True) for s in stores))]
            for a in answers:
                self.assertEqual((a.values, a.reasons), (answers[0].values, answers[0].reasons))


if __name__ == "__main__":
    unittest.main()
