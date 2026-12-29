"""Format and replay, without files: rules 1 to 19, 23, 25 and 26."""
from collections import Counter
from itertools import combinations, permutations
import json
import random
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aikb_app.storage.records import (EXT, LIMIT, OPEN, Index, Item, Reason, b32, candidate, check, encode, file_name, new_id, read,
                     split_name, state_of, tag, tags_of)

WS = "w" * 26
ALL = ("personal", "work")


def mem(name):
    return b32(name.encode(), 26)


def rec(*entries, n=None, op=None, basis="explicit", **fields):
    """A record; `n` gives it a fixed nonce."""
    return {"version": 4, "workspace": WS, "nonce": new_id() if n is None else b32(str(n).encode(), 26),
            "basis": {"type": basis, "by": "owner"}, "entries": list(entries),
            **({"operation": {"id": mem(op)}} if op else {}), **fields}


def item(record):
    return read("", encode(record), WS)


def ref(record, n=0):
    return f"{item(record).ref}:{n}"


def add(m, value, scope="personal", **k):
    return {"kind": "add", "memory": mem(m), "scope": scope, "value": value, **k}


def change(kind, m, value, *parents, scope="personal", **k):
    parents = sorted(ref(p) if isinstance(p, dict) else p for p in parents)
    return {"kind": kind, "memory": mem(m), "scope": scope, "parents": parents, **({} if kind == "delete" else {"value": value}), **k}


def reject(text, scope="personal"):
    return {"kind": "reject", "candidate": cand(text, scope)}


def cand(text, scope="personal"):
    return candidate(WS, scope, text)


def retract(op, *records):
    return {"kind": "retract", "operation": mem(op), "records": sorted(item(r).ref for r in records)}


def dismiss(target):
    return {"kind": "dismiss", "record": target if isinstance(target, str) else item(target).ref}


def index(known, active=None, flawed=()):
    i = Index(WS)
    for r in known:
        i.add(item(r))
    for f in flawed:
        i.add(f)
    for r in known if active is None else active:
        i.set_active(item(r).ref, True)
        i.mark(i.here, item(r).ref)
    return i


def shown(m, known, active=None, flawed=(), scopes=ALL):
    """The value, None, or OPEN when the caller is told that it is withheld."""
    a = index(known, active, flawed).answer(scopes)
    return a.values.get(mem(m)) or (OPEN if any(r.memory == mem(m) for r in a.reasons) else None)


def damaged(record, raw=b""):
    return read(item(record).name, raw, WS)


# The oracle: section 4 written a second time, without indexes, caches or shortcuts.

def model(memory, records, flawed=()):
    """records: {ref: record}. -> tips, problems, state, scopes, refs of the flawed that affect it"""
    gone = {e["record"] for r in records.values() for e in r["entries"] if e["kind"] == "dismiss"}
    every = {f"{i}:{n}": (e, (r.get("operation") or {}).get("id"), i) for i, r in records.items() if i not in gone
             for n, e in enumerate(r["entries"])}
    rows = {k: e for k, (e, _, _) in every.items() if e.get("memory") == memory}
    par = {k: set(e.get("parents", ())) for k, e in rows.items()}
    ops, inside = {every[k][1] for k in rows if rows[k]["kind"] == "add"} - {None}, {every[k][2] for k in rows}
    cited = set().union(*par.values())
    for k, (e, _, i) in every.items():
        if e["kind"] == "retract":
            hit = ({x for x in rows if rows[x]["kind"] == "add" and every[x][1] == e["operation"]}
                   | {c for c in cited if c.split(":")[0] in e["records"]})
            if hit:
                rows[k], par[k] = {"kind": "retract"}, hit
                inside.add(i)
                ops.add(e["operation"])
    problems = {}
    mine = ({tag("memory", WS, memory)} | {tag("candidate", WS, e["candidate"]) for e in rows.values() if "candidate" in e}
            | {tag("operation", WS, o) for o in ops} | {tag("record", WS, i) for i in inside})
    problems.update({f.ref: f.code for f in flawed if rows and f.ref not in gone and mine & set(f.tags)})
    touching = set(problems)
    def cover(k):
        e, same = rows[k], [cover(p) for p in par[k] if p in rows and rows[p].get("candidate") == rows[k].get("candidate")]
        return par[k].union(*same) if e["kind"] == "resolve" else set.intersection(*same) if same else set()
    for k, e in rows.items():
        before = [rows[p] for p in par[k] if p in rows]
        if e["kind"] == "resolve":
            need = {p["candidate"] if p["scope"] == e["scope"] else candidate(WS, e["scope"], e["value"])
                    for p in before if "candidate" in p and p["value"] == e["value"]}
            if need and e.get("candidate") not in need:
                problems[k] = "invalid"
        elif e["kind"] in ("replace", "delete"):
            for p in par[k] - rows.keys():
                problems[k if p in every else p] = "invalid" if p in every else "missing"
            if any(p.get("scope", e["scope"]) != e["scope"] for p in before):
                problems[k] = "invalid"
            if e["kind"] == "replace" and (len({(p.get("value"), p.get("valid_from"), p.get("valid_to")) for p in before}) > 1 or any(
                    p.get("value") is not None and p.get("candidate") != e.get("candidate") for p in before)):
                problems[k] = "invalid"
    settled = set().union(*(par[k] for k, e in rows.items() if e["kind"] == "resolve"))
    problems = {k: c for k, c in problems.items() if k not in settled}
    tips = rows.keys() - set().union(*par.values())
    for t in tips:
        if rows[t].get("value") is not None and "candidate" in rows[t]:
            problems.update({k: "rejected" for k, (e, _, _) in every.items() if e["kind"] == "reject"
                             and e["candidate"] == rows[t]["candidate"] and k not in cover(t)})
    states = {state_of(rows[t]) if "scope" in rows[t] else None for t in tips}
    scopes = {s for t in tips for s in ([rows[t]["scope"]] if "scope" in rows[t] else [rows[p]["scope"] for p in par[t] if p in rows])}
    return tips, problems, OPEN if problems or len(states) > 1 else next(iter(states), None), scopes, touching


class Format(unittest.TestCase):
    def test_worked_example(self):
        raw = (b'# AIKB record 43csxd6u7yk7v664k2ct6bqluf\n\n```json\n{"basis": {"by": "owner", "type": "explicit"}, "entries": '
               b'[{"kind": "delete", "memory": "mmmmmmmmmmmmmmmmmmmmmmmmmm", "parents": ["pppppppppppppppppppppppppp:0"], "scope": '
               b'"personal"}], "nonce": "nnnnnnnnnnnnnnnnnnnnnnnnnn", "version": 4, "workspace": "wwwwwwwwwwwwwwwwwwwwwwwwww"}\n```\n')
        found = read("anything at all", raw, WS)
        self.assertEqual((found.ref, found.name), ("43csxd6u7yk7v664k2ct6bqluf", "43csxd6u7yk7v664k2ct6bqluf.4smynw7oo5.aikb-record"))
        self.assertEqual(read("x", raw.replace(b"\n", b"\r\n"), WS).ref, found.ref)
        self.assertEqual(encode(json.loads(raw.split(b"\n")[3])), raw)
        for broken in (raw[:-1], raw + b"\n", b"\xef\xbb\xbf" + raw, raw.replace(b"personal", b"Personal"), raw.replace(b"43c", b"43d")):
            self.assertEqual(read("x", broken, WS).code if read("x", broken, WS) else "ignored",
                             "ignored" if broken[:1] == b"\xef" else "damaged_record")

    def test_validation(self):
        a = "a" * 26 + ":0"
        good = [rec(add("m", "v")), rec(change("resolve", "m", None, a)), rec(change("resolve", "m", "v", a, "x-" + "a" * 26, "b" * 26)),
                rec(reject("v")), rec(add("m", "v", source={"note": "n", "section": "s", "revision": "r"}, observed_at="2026-01-02",
                                          valid_from="2026-01-02T03:04:05Z", evidence="e"), created_at="2026-01-02", extracted_by="x"),
                rec(add("m", "\x1c")), rec({"kind": "retract", "operation": "a" * 26, "records": ["b" * 26]}),
                rec(*(add(f"m{i}", "v") for i in range(100))), rec(add("m", "v", candidate=cand("v")), basis="policy"),
                rec(add("m", "v"), operation={"id": "a" * 26, "part": 1, "of": 2})]
        for r in good:
            check(r)
            self.assertIsNone(item(r).code)
        bad = [rec(), rec(add("m", " \u3000\t")), rec(add("m", None)), rec(add("m", "v", scope="Work")), rec(add("m", "v", parents=[a])),
               rec(add("m", "v", evidence=None)), rec(add("m", "v", valid_from="soon")), rec(add("m", "v", undoes=a)),
               rec(add("m", "v"), add("m", "w")), rec(change("replace", "m", "v")), rec(change("replace", "m", "v", "a" * 26 + ":00")),
               rec(change("replace", "m", "v", "x-" + "a" * 26)), rec(change("delete", "m", None, a, a)), rec(change("resolve", "m", "v", a), basis="policy"),
               rec({"kind": "dismiss", "record": "a" * 26}, reject("v")), rec({"kind": "erase", "record": "a" * 26, "entries": []}),
               rec({"kind": "retract", "operation": "a" * 26, "records": ["b" * 26], "keep": {}}),
               rec(add("m", "v", candidate=cand("v")), reject("v")), rec(*(add(f"m{i}", "v") for i in range(101))),
               rec(*(change("delete", f"m{i}", None, a) for i in range(9))), rec(add("m", "v"), extra=1), rec(add("m", "v"), operation={"id": "a" * 26, "part": 0}),
               rec(add("m", "v"), basis="policy"), rec(add("m", "v", candidate=cand("other")), basis="policy"), rec(add("m", "a\0b")), rec(add("m", "a\ud800"))]
        bad += [rec(add("m", "v", valid_from=d)) for d in ("2026-02-30", "2025-02-29", "0000-01-01", "2026-13-01", "2026-01-01T24:00:00Z",
                                                           "2026-01-01T23:60:00Z", "2026-01-01T23:59:60Z", "2026-01-01T23:59", "2026-1-1")]
        bad += [rec(change("resolve", "m", None, a, **k)) for k in ({"candidate": cand("v")}, {"evidence": "e"}, {"valid_to": "2026-01-01"})]
        for r in bad:
            with self.assertRaises(ValueError, msg=r):
                encode(r)
            line = json.dumps(r, sort_keys=True).encode()
            found = read("x", b"# AIKB record " + b32(line, 26).encode() + b"\n\n```json\n" + line + b"\n```\n", WS)
            self.assertEqual((found.code, found.ref), ("invalid_record", b32(line, 26)), r)
        with self.assertRaises(ValueError):
            encode(rec(add("m", "x" * LIMIT)))
        line = encode(good[0]).split(b"\n")[3].replace(b'"version": 4', b'"version": 4, "version": 4')
        self.assertEqual(read("x", b"# AIKB record " + b32(line, 26).encode() + b"\n\n```json\n" + line + b"\n```\n", WS).code, "invalid_record")

    def test_malformed_content_never_raises(self):
        junk = [None, True, 0, 1.5, "", "x", [], {}, [[]], {"a": 1}, "\ud800", ["a", "a"], 10 ** 20, [None], [{}]]
        for r in (rec(add("m", "v", source={"note": "n"}), op="o"), rec(change("resolve", "m", "v", "a" * 26 + ":0")),
                  rec(retract("o", rec(add("m", "v"))))):
            spots = [(r, k) for k in r] + [(h, k) for h in (r["basis"], r["entries"][0], r.get("operation", {})) for k in h]
            for holder, key in spots:
                original = holder[key]
                for value in junk:
                    holder[key] = value
                    line = json.dumps(r, sort_keys=True).encode()
                    raw = b"# AIKB record " + b32(line, 26).encode() + b"\n\n```json\n" + line + b"\n```\n"
                    found = read("x", raw, WS)
                    if found != "other_workspace" and not found.code:
                        self.assertEqual(encode(r), raw)
                holder[key] = original
        for depth in (b"[" * 100_000, b'{"a":' * 100_000):
            raw = b"# AIKB record " + b32(depth, 26).encode() + b"\n\n```json\n" + depth + b"\n```\n"
            self.assertEqual(read("x", raw, WS).code, "invalid_record")

    def test_b2_s5_names(self):
        eight = rec(*(change("delete", f"m{i}", None, "a" * 26 + ":0") for i in range(8)))
        name, tags = item(eight).name, tags_of(eight)
        self.assertEqual(len(name), 126)
        for changed in (name, name.upper(), name.replace(EXT, " 2" + EXT), name.replace(EXT, " (conflicted copy)" + EXT),
                        name.replace(EXT, "-LAPTOP" + EXT), "Conflicted copy of " + name, "." + name, name[:-4], "sub-" + name):
            self.assertEqual(split_name(changed), (name[:26], tags), changed)
            self.assertEqual(read(changed, encode(eight), WS).name, name)
            self.assertEqual(read(changed, b"", WS).tags, tags)
        self.assertEqual(len(split_name("a" * 26 + "." + "-".join(b32(bytes([i]), 10) for i in range(19)))[1]), 8)
        self.assertIsNone(read(".DS_Store", b"x", WS))
        self.assertIsNone(read(".aikb-tmp", b"x", WS))
        self.assertIsNone(read("README.md", b"x", WS))
        self.assertEqual(read("note", b"# AIKB record x", WS).code, "damaged_record")
        self.assertEqual(read("x.AIKB-rec", b"x", WS).code, "damaged_record")
        again = damaged(eight)
        self.assertEqual(read(again.name, b"", WS).ref, again.ref)
        renamed = file_name(again.ref, again.tags)
        self.assertEqual((read(renamed, b"", WS).ref, read(renamed, b"z", WS).ref), (again.ref, again.ref))
        self.assertNotEqual(damaged(eight).ref, damaged(rec(add("m", "v"))).ref)  # empty files stay distinct

    def test_candidate(self):
        same = {cand(t) for t in ("I like te\u0301a", "  i LIKE\r\n t\u00e9a\u3000", "I\tlike t\u00e9a")}
        self.assertEqual(len(same), 1)
        self.assertEqual(len({cand("x"), cand("x", "work"), cand("y")}), 3)
        self.assertEqual(cand("Path /A"), cand("Path /a"))  # an accepted limit


class Replay(unittest.TestCase):
    a, b, c = rec(add("m", "one"), n=1), rec(add("m", "two"), n=2), rec(add("m", "three"), n=3)

    def test_c1_late_version_reopens(self):
        pick = rec(change("resolve", "m", "chosen", self.a, self.b))
        self.assertEqual(shown("m", [self.a, self.b, pick]), "chosen")
        self.assertEqual(shown("m", [self.a, self.b, pick, self.c]), OPEN)

    def test_unmerged_and_lost(self):
        a, gone, edit = self.a, rec(change("delete", "m", None, self.a)), rec(change("replace", "m", "new", self.a))
        for known, active in (([a], []), ([a, gone], [a]), ([a, edit], [a])):
            i = index(known, active)
            i.mark(i.here, item(a).ref)
            self.assertEqual({r.memory for r in i.answer(ALL).reasons}, {mem("m")})
        self.assertEqual(shown("m", [a, gone]), None)
        i = index([a], [])
        self.assertEqual(i.answer(ALL), ({}, True, (), (Reason("waiting_addition", mem("m")),)))
        self.assertEqual(i.answer(["work"]), ({}, True, (), ()))

    def test_rule_22_damage_is_never_only_a_notice(self):
        """The two readings settled after round 5."""
        a = self.a
        flaw = damaged(rec(change("delete", "m", None, a)))
        pick = rec(change("resolve", "m", "v", a, flaw.ref))
        self.assertEqual(index([a, pick], []).answer(ALL).notices, (Reason("waiting_addition", mem("m")),))
        self.assertEqual(index([a, pick], [], [flaw]).answer(ALL), ({}, False, (Reason("waiting_for_merge", mem("m")),), ()))
        i = index([a, rec(dismiss(flaw.ref))], [], [flaw])  # the dismissal waits
        self.assertEqual(i.answer(ALL), ({}, False, (Reason("damaged_record"),), (Reason("waiting_addition", mem("m")),)))
        gone = rec(dismiss(a))
        i = index([a, gone], [a], [flaw])
        self.assertEqual(i.answer(["work"]), ({}, False, (Reason("damaged_record"),), ()))
        self.assertEqual(i.answer(["personal"]), ({}, False, (Reason("damaged_record"), Reason("waiting_for_merge", mem("m"))), ()))

    def test_damage_is_settled_by_its_own_digest(self):
        gone = rec(change("delete", "m", None, self.a))
        first, second = damaged(gone, b"x"), damaged(gone, b"y")
        self.assertEqual(shown("m", [self.a], flawed=[first]), OPEN)
        keep = rec(change("resolve", "m", "one", self.a, first.ref))
        self.assertEqual(shown("m", [self.a, keep], flawed=[first]), "one")
        self.assertEqual(index([self.a, keep], flawed=[first]).answer(ALL).complete, True)
        self.assertEqual(shown("m", [self.a, keep], flawed=[first, second]), OPEN)
        self.assertEqual(shown("m", [self.a, keep, gone], flawed=[first]), OPEN)
        self.assertEqual(shown("m", [self.a, rec(dismiss(first.ref))], flawed=[first]), "one")
        self.assertEqual(shown("m", [self.a, gone, rec(dismiss(gone))]), "one")
        self.assertEqual(shown("m", [self.a, gone], flawed=[damaged(rec(dismiss(gone)))]), OPEN)

    def test_review1_scope_moves(self):
        old = rec(add("m", "same", scope="work"))
        move = rec(change("resolve", "m", "same", old, scope="personal"))
        i = index([old, move], [old])
        for scope in ALL:
            self.assertEqual(i.answer([scope]), ({}, False, (Reason("waiting_for_merge", mem("m")),), ()))
        i = index([old, move])
        self.assertEqual(i.answer(["work"]), ({}, True, (), ()))
        self.assertEqual(i.answer(["personal"]).values, {mem("m"): "same"})
        dated = rec(change("resolve", "m", "same", old, scope="work", valid_to="2020-01-01"))
        self.assertEqual(shown("m", [old, dated], [old]), OPEN)

    def test_review3_candidates(self):
        s = "statement"
        hint, no = rec(add("m", s, candidate=cand(s))), rec(reject(s))
        self.assertEqual(shown("m", [hint, no]), OPEN)
        self.assertEqual(shown("m", [hint, rec(change("resolve", "m", s, hint))]), OPEN)  # it may not shed the candidate
        kept = rec(change("resolve", "m", s, hint, candidate=cand(s)))
        self.assertEqual((shown("m", [hint, kept]), shown("m", [hint, kept, no])), (s, OPEN))
        self.assertEqual(shown("m", [hint, no, rec(change("resolve", "m", "my words", hint))]), "my words")
        yes = rec(change("resolve", "m", s, hint, no, candidate=cand(s)))
        self.assertEqual((shown("m", [hint, no, yes]), shown("m", [hint, no, yes, rec(reject(s))])), (s, OPEN))
        moved = lambda **k: rec(change("resolve", "m", s, hint, scope="work", **k))
        self.assertEqual([shown("m", [hint, moved(**k)]) for k in ({}, {"candidate": cand(s)}, {"candidate": cand(s, "work")})], [OPEN, OPEN, s])
        self.assertEqual(shown("m", [hint, no, moved(candidate=cand(s, "work"))]), s)
        self.assertEqual(shown("m", [hint, rec(reject(s, "work")), moved(candidate=cand(s, "work"))]), OPEN)
        # A rejection reaches every memory with that suggestion; approval counts for one. Typed text has no candidate.
        other, typed = rec(add("n", s, candidate=cand(s))), rec(add("t", s))
        known = [hint, other, typed, no, yes]
        self.assertEqual([shown(m, known) for m in "mnt"], [s, OPEN, s])
        again = rec(change("replace", "m", s, rec(change("delete", "m", None, hint)), candidate=cand(s)))
        self.assertEqual(shown("m", [hint, no, rec(change("delete", "m", None, hint)), again]), OPEN)

    def test_s1_undo(self):
        first, second = rec(add("m", "i"), add("n", "i"), op="o"), rec(add("p", "i"), op="o")
        edit, undo = rec(change("replace", "m", "mine", ref(first))), rec(retract("o", first))
        self.assertEqual([shown(m, [first, second, edit, undo]) for m in "mnp"], [OPEN, None, None])
        keep = rec(change("resolve", "m", "mine", edit, undo, ref(first)))
        self.assertEqual([shown("m", k) for k in ([first, edit, undo, keep], [edit, undo, keep], [undo, keep])], ["mine"] * 3)
        own = rec(change("resolve", "m", "OWN", ref(first)))  # made without seeing the undo
        self.assertEqual([shown("m", k) for k in ([first, own, undo], [own, undo])], [OPEN, OPEN])
        self.assertEqual([shown(m, [first, second, edit], flawed=[damaged(undo)]) for m in "mnp"], [OPEN] * 3)
        self.assertEqual(shown("n", [first, undo, rec(dismiss(undo))]), "i")
        # An approval made before the undo, on a device that lost both the import and the edit.
        hint = rec(add("m", "i", candidate=cand("i")), op="o")
        edit, no = rec(change("replace", "m", "mine", hint, candidate=cand("i"))), rec(reject("i"))
        yes = rec(self.resolution(index([hint, edit, no]), "m", "mine"))
        self.assertEqual(shown("m", [hint, edit, no, yes]), "mine")
        self.assertEqual(shown("m", [yes, rec(retract("o", hint))]), OPEN)
        back = rec(change("replace", "p", "again", undo))
        self.assertEqual(shown("p", [second, undo, back]), "again")

    def test_cross_memory_and_disagreeing_parents(self):
        n = rec(add("n", "x"))
        self.assertEqual(shown("m", [self.a, n, rec(change("replace", "m", "z", self.a, n))]), OPEN)
        self.assertEqual(shown("m", [self.a, self.b, rec(change("replace", "m", "z", self.a, self.b))]), OPEN)
        self.assertEqual(shown("m", [self.a, self.b, rec(change("delete", "m", None, self.a, self.b))]), None)
        edit, gone = rec(change("replace", "m", "two", self.a)), rec(change("delete", "m", None, self.a))
        self.assertEqual(shown("m", [self.a, edit, gone, rec(change("replace", "m", "three", edit, gone))]), OPEN)
        self.assertEqual(shown("m", [self.a, gone, rec(change("replace", "m", "three", gone))]), "three")
        twin = rec(add("m", "one"))
        self.assertEqual(shown("m", [self.a, twin, rec(change("replace", "m", "z", self.a, twin))]), "z")
        self.assertEqual(shown("m", [self.a, rec(change("replace", "m", "z", self.a, scope="work"))]), OPEN)

    def test_long_history(self):
        chain = [self.a]
        for i in range(3000):
            chain.append(rec(change("replace", "m", f"v{i}", chain[-1])))
        random.Random(1).shuffle(chain)
        self.assertEqual(shown("m", chain), "v2999")

    def test_every_order_and_split(self):
        """An import, an edit, an undo, two resolves, a delete, a rejection and an approval. The expected
        result comes from who had seen what, not from the rules."""
        q, text = cand("imported"), {}
        imp = rec(add("m", "imported", candidate=q), n="imp", op="o")
        edit = rec(change("replace", "m", "edit", imp, candidate=q), n="edit")
        undo, no = rec(retract("o", imp), n="undo"), rec(reject("imported"), n="no")
        own = rec(change("resolve", "m", "own", imp, candidate=q), n="own")
        after = rec(change("resolve", "m", "after", imp, edit, undo, candidate=q), n="after")
        yes = rec(change("resolve", "m", "yes", imp, edit, no, candidate=q), n="yes")
        drop = rec(change("delete", "m", None, edit), n="drop")
        records = dict(imp=imp, edit=edit, undo=undo, no=no, own=own, after=after, yes=yes, drop=drop)
        text = dict(imp="imported", edit="edit", own="own", after="after", yes="yes")
        seen = dict(imp="", undo="imp", no="", edit="imp", own="imp", after="imp edit undo", yes="imp edit no", drop="imp edit")
        items = {k: item(r) for k, r in records.items()}
        def build(known, active):
            i = Index(WS)
            for k in known:
                i.add(Item(items[k].ref, None, items[k].entries, items[k].operation, items[k].tags))
            for k in active:
                i.set_active(items[k].ref, True)
                i.mark(i.here, items[k].ref)
            return i
        final = {}
        for size in range(1, 9):
            for known in combinations(records, size):
                state = build(known, known).view(mem("m")).state
                final[known] = state
                allowed = [k for k in known if k in text and all(w == k or w in seen[k].split() for w in known)]
                if state and state != OPEN:
                    self.assertIn(state[1], [text[k] for k in allowed], known)
                elif not state:
                    self.assertEqual(allowed, [], known)
                if size <= 5:
                    for order in permutations(known):
                        self.assertEqual(build(order, order).view(mem("m")).state, state, order)
                for n in range(size + 1):
                    for active in combinations(known, n):
                        i = build(known, active)
                        value = i.answer(ALL).values.get(mem("m"))
                        if value:
                            self.assertEqual((final.get(active) or [0, 0])[1], value)
                            self.assertEqual(state[1], value)
                        elif n and size <= 6 and i.trouble.get(mem("m"), [()])[0]:  # one resolve frees it, now and after the merge
                            fix = item(rec(self.resolution(i, "m", "fix")))
                            i.add(fix)
                            i.set_active(fix.ref, True)
                            self.assertEqual(i.answer(ALL).values, {mem("m"): "fix"}, (known, active))
                            for k in known:
                                i.set_active(items[k].ref, True)
                            self.assertEqual(i.answer(ALL).values, {mem("m"): "fix"}, (known, active))

    @staticmethod
    def resolution(i, m, value, scope="personal"):
        parents, q = i.outstanding(mem(m), value, scope)
        while True:
            e = {"kind": "resolve", "memory": mem(m), "scope": scope, "value": value, "parents": parents, **({"candidate": q} if q else {})}
            i.add(Item("trial", entries=[e]))
            i.set_active("trial", True)
            more, _ = i.outstanding(mem(m), value, scope, parents)
            i.remove("trial")
            if set(more) <= {*parents, "trial:0"}:
                return e
            parents = sorted({*more} - {"trial:0"})

    def test_random_histories_match_the_model(self):
        counts = Counter()
        for seed in range(6000):
            rng = random.Random(seed)
            records, revisions = [], {m: [] for m in "abc"}
            for n in range(rng.randint(2, 9)):
                m, scope, text = rng.choice("abc"), rng.choice(["personal"] * 4 + ["work"]), rng.choice(["t1", "t2"])
                kind = rng.choice(["add", "add", "replace", "replace", "delete", "resolve", "resolve", "reject", "retract", "dismiss"])
                pool = revisions[m] if rng.random() < .93 else sum(revisions.values(), [])
                parents = rng.sample(pool, min(len(pool), rng.choice([1, 1, 2, 3])))
                if rng.random() < .05:
                    parents.append("z" * 26 + ":0")
                extra = {"candidate": cand(text, scope)} if rng.random() < .7 else {}
                if kind == "add":
                    e = add(m, text, scope, **extra)
                elif kind == "reject":
                    e = reject(text, scope)
                elif kind == "retract":
                    e = retract(rng.choice("op"), *[r for r in records if "operation" in r] or [rec(add("x", "x"), n=0)])
                elif kind == "dismiss" and records:
                    e = dismiss(rng.choice(records))
                elif parents and kind != "dismiss":
                    e = change(kind, m, text, *parents, scope=scope, **({} if kind == "delete" else extra))
                    if kind == "resolve" and rng.random() < .15:
                        e["value"] = None
                        e.pop("candidate", None)
                else:
                    continue
                records.append(rec(e, n=(seed, n), op=rng.choice("op") if kind == "add" and rng.random() < .6 else None))
                if "memory" in e:
                    revisions[m].append(ref(records[-1]))
            hurt = [r for r in records if rng.random() < .12]
            good = {item(r).ref: r for r in records if r not in hurt}
            flawed = [damaged(r, rng.choice([b"junk", b"", None])) for r in hurt]
            active = {k: r for k, r in good.items() if rng.random() < .75}
            answers = []
            for _ in range(3):
                i, items = Index(WS), [*map(item, good.values()), *flawed]
                rng.shuffle(items)
                for x in items:
                    i.add(x)
                    if rng.random() < .3:
                        i.settle()
                    if x.ref in active:
                        i.set_active(x.ref, True)
                        i.mark(i.here, x.ref)
                extra = item(rec(add("a", "gone again")))
                i.add(extra)
                i.settle()
                i.remove(extra.ref)
                answers.append(i.answer(ALL))
            self.assertEqual(answers[0], answers[1])
            self.assertEqual(answers[1], answers[2])
            dismissed = lambda rs: {e["record"] for r in rs.values() for e in r["entries"] if e["kind"] == "dismiss"}
            placed = {p for r in good.values() for e in r["entries"] if e["kind"] == "resolve" for p in e["parents"]} | dismissed(active)
            for m in map(mem, "abc"):
                (_, _, now, near, by), (_, _, later, far, on) = model(m, active, flawed), model(m, good, flawed)
                withheld = now != later or later == OPEN
                told = {r.memory for r in (*answers[0].reasons, *answers[0].notices)}
                counts[withheld, later is None] += 1
                self.assertEqual(answers[0].values.get(m), None if withheld or not later else later[1], seed)
                self.assertEqual(m in told, bool(withheld and near | far), seed)
                placed |= on | by & dismissed(good)
                for scope in ALL:
                    a = i.answer([scope])
                    self.assertEqual(m in {r.memory for r in (*a.reasons, *a.notices)}, withheld and scope in near | far, seed)
            bare = {f.code for f in flawed if f.ref not in placed}  # what concerns no known memory is told to everyone
            for scope in ALL:
                self.assertEqual({r.code for r in i.answer([scope]).reasons if not r.memory}, bare, seed)
                counts["bare", bool(bare)] += 1
        self.assertGreater(min(counts.values()), 100)


if __name__ == "__main__":
    unittest.main()
