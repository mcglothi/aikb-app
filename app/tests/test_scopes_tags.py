"""Owner sharing and tags through the record APIs, with device-local grants."""
import json
import os
from pathlib import Path
import shutil

import pytest

from aikb_app import archive, export_all, inbox, memory_sources, memory_store as memories, ranking, semantic
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1.mcp_adapter import AikbM1McpAdapter
from aikb_app.storage import ledger, records


def open_device(root):
    return Aikb2PreviewBackend(root, root.parent / (root.name + "-stage"), root.parent / (root.name + "-state"))


@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.setenv("AIKB_APP_HOME", str(tmp_path / "app"))
    root = tmp_path / "workspace"
    memories.create_workspace(root)
    backend = open_device(root)
    backend.set_assistant_access("codex", "read-write", ["work"])
    backend.set_assistant_access("claude-code", "read-only", ["personal"])
    return backend, Aikb2JsBridge(backend)


def add(bridge, text, scope="work", **fields):
    result = bridge.record_add(text, scope, **fields)
    assert result["status"] == "ok", result
    return result["changes"][0]


def row(edit):
    return dict(memory=edit["memory"], expected=[edit["revision"]])


def test_assistant_projection_and_ranking(device, monkeypatch):
    backend, bridge = device
    root = backend.workspace_dir
    fixed = iter(["2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", "2026-07-01T00:00:00Z",
                  "2026-07-02T00:00:00Z", "2026-07-03T00:00:00Z"])
    make = memories._make

    def dated(store, *entries, **fields):
        record = make(store, *entries, **fields)
        record["created_at"] = next(fixed)
        return record

    monkeypatch.setattr(memories, "_make", dated)
    first = add(bridge, "Spring apples and pears")
    add(bridge, "Autumn apples and pears")
    saved = []

    def rank(self, query, documents):
        documents = list(documents)
        saved.append([(d.title, d.labels, semantic._describe(d), d.payload.get("saved"))
                      for d in documents if isinstance(d.payload, dict)])
        return ranking.rank(query, documents)

    monkeypatch.setattr(semantic.Meaning, "rank", rank)
    mcp = AikbM1McpAdapter(root, root.parent / "stage", "codex")
    before = backend.assistant_retrieve("codex", "apples")
    wire_before = mcp.aikb_search("apples")
    selected = row(first)
    preview = bridge.record_preview_scopes(**selected, scopes=["work", "personal/secret-project"])
    moved = bridge.record_set_scopes(**selected, scopes=["work", "personal/secret-project"],
                                     confirmation=preview["confirmation"])
    assert moved["status"] == "ok", moved
    tagged = bridge.record_set_tags(first["memory"], [moved["revision"]], ["private-label"])
    assert tagged["status"] == "ok", tagged
    assert backend.assistant_retrieve("codex", "apples") == before
    assert mcp.aikb_search("apples") == wire_before
    assert all(inputs == saved[0] for inputs in saved)
    assert backend.assistant_retrieve("codex", "private-label")["matches"] == []
    assert backend.assistant_retrieve("codex", "secret-project")["matches"] == []
    assert backend.assistant_retrieve("codex", "", domain="personal/secret-project") == (
        backend.assistant_retrieve("codex", "", domain="unknown"))

    backend.set_assistant_access("codex", "read-only", ["work", "personal"])
    hits = backend.assistant_retrieve("codex", "apples")["matches"]
    shared, = [hit for hit in hits if hit.get("memory_id") == first["memory"]]
    assert shared["scopes"] == ["personal/secret-project", "work"]
    assert "private-label" not in json.dumps(hits)
    filtered, = [m for m in backend.assistant_retrieve("codex", "", domain="work")["matches"]
                 if m.get("memory_id") == first["memory"]]
    assert filtered["domain"] == "work" and "scopes" not in filtered


def test_hidden_source_and_rejection_reasons(device):
    backend, bridge = device
    root = backend.workspace_dir
    note = root / "personal" / "hidden-origin.md"
    note.parent.mkdir(exist_ok=True)
    note.write_text("# Orchard\nKeep the ripe apples\n")
    source = memory_sources.Reader(root).capture(dict(note="personal/hidden-origin.md", section="Orchard"),
                                                 lambda *_: True)
    assert source
    mid = memories.add(root, ["work", "personal"], "Keep the ripe apples", source=source, tags=["Private"])
    hit, = backend.assistant_retrieve("codex", "apples")["matches"]
    assert not {"tags", "from", "scopes"} & hit.keys()
    assert "hidden-origin" not in json.dumps(hit)
    hidden = add(bridge, "Hidden pears", "personal", tags=["Private"])
    with memories._open(root, save=True) as store:
        workspace = memories._workspace_id(root)
        for text in ("Hidden pears", "Keep the ripe apples"):
            store.save(store.make(dict(kind="reject", candidate=records.candidate(workspace, "personal", text))))
    answer = backend.assistant_retrieve("codex", "apples")
    assert answer["matches"] == []
    assert [(r["code"], r["memory_id"]) for r in answer["reasons"]] == [("rejected", mid)]
    assert hidden["memory"] not in json.dumps(answer)
    assert all(word not in json.dumps(answer) for word in ("personal", "Private", "hidden-origin"))
    assert next(m for m in bridge.record_overview()["memories"] if m["memory"] == mid)["reasons"] == ["rejected"]


def test_inbox_no_hidden_duplicate_and_approval_checks_destinations(device):
    backend, bridge = device
    mcp = AikbM1McpAdapter(backend.workspace_dir, backend.workspace_dir.parent / "stage", "codex")
    add(bridge, "Bring a lantern", "personal", tags=["Hidden"])
    assert bridge.set_assistant_auto_save("codex", True)["status"] == "ok"
    assert mcp.aikb_remember("Bring a lantern", domain="work") == ("Saved", False)
    with memories._open(backend.workspace_dir) as store:
        items, _, _ = store.owner_snapshot()
        assert [(m["scope"], m.get("tags")) for m in items if m["scope"] == "work"] == [("work", None)]
    assert bridge.set_assistant_auto_save("codex", False)["status"] == "ok"
    add(bridge, "Map the river", scopes=["personal", "work/north"], tags=["Hidden"])
    assert mcp.aikb_remember("Map the river", domain="work") == ("Sent for review", False)
    proposal, = bridge.record_overview()["inbox"]
    answer = bridge.record_inbox_decide(proposal["id"], "approve", seen=proposal["seen"],
                                       scopes=["work", "work/north"], tags=["Explore"])
    assert answer["status"] == "error" and answer["scopes"] == ["work/north"]
    answer = bridge.record_inbox_decide(proposal["id"], "approve", seen=proposal["seen"],
                                       scopes=["work", "work/south"], tags=["Explore"])
    assert answer["status"] == "ok", answer
    saved, = bridge.record_overview(tag="explore")["memories"]
    assert saved["scopes"] == ["work", "work/south"] and saved["tags"] == ["Explore"]
    assert bridge.record_overview()["inbox"] == []


def test_approval_rechecks_grant_at_publication(device):
    backend, bridge = device
    service = backend.m1
    assert inbox.propose(service, "codex", "work", "Bring a compass") == ("Sent for review", False)
    proposal, = inbox.waiting(service)

    def revoke(phase):
        if phase == "prepared":
            data = service._load_grants()
            data["assistants"]["codex"]["mode"] = "read-only"
            service.grants_path.write_text(json.dumps(data))

    with pytest.raises(memories.Unavailable, match="write_access_denied"):
        inbox.decide(service, proposal["id"], "approve", seen=proposal["seen"],
                     scopes=["work", "personal"], tags=["Travel"], step=revoke)
    overview = bridge.record_overview()
    assert overview["status"] == "ok", overview
    assert overview["memories"] == []
    assert overview["inbox"][0]["id"] == proposal["id"]


def test_candidates_follow_retained_scopes_and_rejection(device):
    backend, bridge = device
    root = backend.workspace_dir
    first = add(bridge, "Use the green notebook", scopes=["personal", "work"])
    _, rev = memories.replace(root, first["memory"], "Use the yellow notebook", with_revision=True)
    selected = dict(memory=first["memory"], expected=[rev])
    scopes = ["work", "work/projects"]
    preview = bridge.record_preview_scopes(**selected, scopes=scopes)
    saved = bridge.record_set_scopes(**selected, scopes=scopes, confirmation=preview["confirmation"])
    assert saved["status"] == "ok", saved
    workspace = memories._workspace_id(root)
    retained = records.candidate(workspace, "work", "Use the green notebook")
    entering = records.candidate(workspace, "work/projects", "Use the yellow notebook")
    with memories._open(root, save=True) as store:
        record, _ = store.record(saved["revision"].split(":")[0])
        assert record["entries"][0]["candidates"] == {"work": retained, "work/projects": entering}
        store.save(store.make(dict(kind="reject", candidate=retained)))
        assert not store.recall({"work/projects"}).values
        assert store.has_text("work/projects", "Use the yellow notebook")  # held duplicate
        entry = store.outstanding(first["memory"], "Use the yellow notebook", scopes)
        store.save(store.make(entry))
    assert memories.recall(root, {"work/projects"})["memories"][0]["value"] == "Use the yellow notebook"


def test_preview_stale_grants_and_two_computers(device, tmp_path):
    backend, bridge = device
    first = add(bridge, "Water on Tuesday")
    second = add(bridge, "Order new brushes")
    rows = [row(first), row(second)]
    preview = bridge.record_preview_scopes_many(rows, ["personal"])
    assert preview["computer"] == "this computer"
    assert preview["assistants"] == {"claude-code": {"gains": 2, "losses": 0}, "codex": {"gains": 0, "losses": 2}}
    assert preview["changes"][first["memory"]]["losses"] == ["codex"]
    backend.disconnect_assistant("claude-code")
    refused = bridge.record_set_scopes_many(rows, ["personal"], preview["confirmation"])
    assert refused["status"] == "confirmation_required"
    assert {m["memory"] for m in bridge.record_overview(scope="work")["memories"]} == {first["memory"], second["memory"]}

    copy = tmp_path / "copy"
    shutil.copytree(backend.workspace_dir, copy, ignore=shutil.ignore_patterns("grants.json"))
    other = open_device(copy)
    other.set_assistant_access("codex", "read-only", ["personal"])
    remote = Aikb2JsBridge(other)
    local_before = bridge.record_preview_scopes_many(rows, ["personal"])
    remote_before = remote.record_preview_scopes_many(rows, ["personal"])
    assert remote_before["assistants"] == {"codex": {"gains": 2, "losses": 0}}
    assert remote.record_set_scopes_many(rows, ["personal"], local_before["confirmation"])["status"] == "confirmation_required"
    saved = bridge.record_set_scopes_many(rows, ["personal"], local_before["confirmation"])
    assert saved["status"] == "ok", saved
    for path in (backend.workspace_dir / "_records").glob("*.aikb-record"):
        shutil.copy2(path, copy / "_records" / path.name)
    assert backend.assistant_retrieve("codex", "")["matches"] == []
    assert len(other.assistant_retrieve("codex", "")["matches"]) == 2
    undo = bridge.record_preview_undo(saved["revision"])
    assert undo["assistants"] == {"codex": {"gains": 2, "losses": 0}}
    assert bridge.record_undo(saved["revision"], undo["confirmation"])["count"] == 2


def test_preview_requires_current_grants_even_with_same_reader_counts(device):
    backend, bridge = device
    added = add(bridge, "Keep a map")
    selected = row(added)
    preview = bridge.record_preview_scopes(**selected, scopes=["work", "personal"])
    backend.disconnect_assistant("claude-code")
    backend.set_assistant_access("claude-code", "read-only", ["personal"])
    stale = bridge.record_set_scopes(**selected, scopes=["work", "personal"], confirmation=preview["confirmation"])
    assert stale["assistants"] == preview["assistants"]
    assert stale["status"] == "confirmation_required"
    assert memories.details(backend.workspace_dir, selected["memory"])["scopes"] == ["work"]


def test_secondary_scope_rejection_and_stale_approval(device):
    backend, bridge = device
    service = backend.m1
    saved = add(bridge, "Keep a field guide", scopes=["personal", "work"])
    assert inbox.propose(service, "codex", "work", "Keep a field guide") == ("Sent for review", False)
    proposal, = bridge.record_overview()["inbox"]
    answer = bridge.record_inbox_decide(proposal["id"], "reject", seen=proposal["seen"])
    assert answer["status"] == "confirm"
    final = bridge.record_inbox_decide(proposal["id"], "reject", seen=proposal["seen"], confirmed=answer["reasons"])
    assert [m["memory"] for m in final["delete_matches"]] == [saved["memory"]]
    assert backend.assistant_retrieve("claude-code", "guide")["matches"] == []

    proposal_text = "Bring a notebook"
    inbox.propose(service, "codex", "work", proposal_text)
    proposal, = bridge.record_overview()["inbox"]
    path = memories.local_dir(backend.workspace_dir) / "inbox" / (proposal["id"] + ".json")
    data = json.loads(path.read_bytes())
    data["text"] = "Bring a pencil"
    path.write_text(json.dumps(data))
    stale = bridge.record_inbox_decide(proposal["id"], "approve", seen=proposal["seen"],
                                       scopes=["work", "personal"], tags=["Trip"])
    assert stale["status"] == "changed"
    assert bridge.record_overview(tag="Trip")["memories"] == []


def test_shared_conflict_resolution_previews_readers(device):
    backend, bridge = device
    root = backend.workspace_dir
    saved = add(bridge, "Water the mint", scopes=["work", "personal"])
    with memories._open(root, save=True) as store:
        entry = store.outstanding(saved["memory"], "Water the mint", ["work"])
        alternative = store.outstanding(saved["memory"], "Water the mint", ["personal"])
        store.save(store.make(entry))
        raw = records.encode(store.make(alternative))
        item = records.read("", raw, memories._workspace_id(root))
        (store.folder / item.name).write_bytes(raw)
    expected = bridge.record_choices(saved["memory"])["tips"]
    args = (saved["memory"], "Water the mint", ["personal"], expected)
    preview = bridge.record_preview_settle(*args)
    assert preview["assistants"] == {"claude-code": {"gains": 1, "losses": 0}}
    assert bridge.record_settle(*args)["status"] == "confirmation_required"
    assert bridge.record_settle(*args, confirmation=preview["confirmation"])["status"] == "ok"
    assert backend.assistant_retrieve("codex", "")["matches"] == []
    assert len(backend.assistant_retrieve("claude-code", "")["matches"]) == 1


def test_one_changed_memory_blocks_all_bulk_edits(device):
    backend, bridge = device
    first, second = add(bridge, "First memory"), add(bridge, "Second memory")
    rows = [row(first), row(second)]
    preview = bridge.record_preview_scopes_many(rows, ["personal"])
    memories.replace(backend.workspace_dir, second["memory"], "Edited memory")
    assert bridge.record_set_scopes_many(rows, ["personal"], preview["confirmation"])["status"] == "error"
    assert bridge.record_set_tags_many(rows, ["Garden"])["status"] == "error"
    assert bridge.record_overview(scope="personal")["memories"] == []
    assert memories.details(backend.workspace_dir, first["memory"])["tips"] == [first["revision"]]


def test_bulk_tag_undo_preserves_later_edits_and_owner_filters(device):
    backend, bridge = device
    root = backend.workspace_dir
    edits = [add(bridge, f"Notebook {n}", scopes=["work", "personal"], tags=["Old"]) for n in range(6)]
    changed = bridge.record_set_tags_many([row(edit) for edit in edits], ["Café"], ["old"])
    assert changed["status"] == "ok" and changed["count"] == len(edits)
    for scope in ("work", "personal"):
        results = bridge.record_overview(query="CAFE\u0301", scope=scope, tag=" Café ")
        assert results["total_memories"] == 6 and results["tags"] == [{"tag": "Café", "count": 6}]
    mid = edits[0]["memory"]
    _, current = memories.replace(root, mid, "Edited notebook", with_revision=True)
    assert bridge.record_set_tags(mid, [current], ["Later"])["status"] == "ok"
    undo = bridge.record_preview_undo(changed["revision"])
    result = bridge.record_undo(changed["revision"], undo["confirmation"])
    assert result["count"] == 6
    detail = memories.details(root, mid)
    assert (detail["value"], detail["tags"]) == ("Edited notebook", ["Later", "Old"])
    assert bridge.record_overview(tag="old")["total_memories"] == 6
    assert bridge.record_overview(query="café")["total_memories"] == 0
    assert bridge.record_undo(changed["revision"], undo["confirmation"])["status"] == "already_undone"


def test_export(device, tmp_path):
    backend, bridge = device
    root = backend.workspace_dir
    shared = add(bridge, "Read outside", scopes=["personal", "work"], tags=["Weekend"])
    plain = add(bridge, "Buy string")
    with memories._open(root) as store:
        one, _ = store.record(plain["revision"].split(":")[0])
        assert one["version"] == 4
        assert set(one["entries"][0]) == {"kind", "scope", "memory", "value", "candidate"}
        held = store.make(dict(kind="replace", memory=shared["memory"], scopes=["personal", "work"],
                               value="Read outside", parents=[shared["revision"]], tags_add=["Later"],
                               candidates=records.candidates_of(one["workspace"],
                                   store.record(shared["revision"].split(":")[0])[0]["entries"][0])))
        raw = records.encode(held)
        item = records.read("", raw, one["workspace"])
        (store.folder / "held").mkdir(exist_ok=True)
        (store.folder / "held" / item.name).write_bytes(raw)
        manifest, files = store.export()
        assert files["_records/held/" + item.name] == raw
    exported = export_all.write(root, tmp_path)
    entries = json.loads((Path(exported["folder"]) / "memories.json").read_bytes())["memories"]
    entry, = [m for m in entries if m["id"] == shared["memory"]]
    assert entry["scopes"] == ["personal", "work"] and entry["tags"] == ["Weekend"]
    arc = tmp_path / "backup.zip"
    archive.create(root, arc)
    restored = tmp_path / "restored"
    archive.restore(arc, restored)
    for path, data in files.items():
        if path.startswith("_records/"):
            assert (restored / path).read_bytes() == data
    assert memories.owner_memories(restored, tag="weekend")["total_memories"] == 1
    copy = tmp_path / "ledger-copy"
    copy.mkdir()
    ledger.restore(files, copy)
    store = ledger.Store(copy, tmp_path / "ledger-local")
    assert store.export()[0] == manifest
    assert store.recall({"personal", "work"}, scope_sets=True).values[shared["memory"]][0] == {"personal", "work"}


def edit(bridge, rows, **changes):
    preview = bridge.record_edit_labels(rows, changes)
    saved = bridge.record_edit_labels(rows, changes, preview["confirmation"], True)
    assert saved["status"] == "ok", saved
    return saved


def undo(bridge, revision):
    preview = bridge.record_preview_undo(revision)
    assert preview["status"] == "ok", preview
    result = bridge.record_undo(revision, preview["confirmation"])
    assert result["status"] == "ok", result
    return result


def now(bridge, memory):
    return next(m for m in bridge.record_overview()["memories"] if m["memory"] == memory)


def here(bridge, *made):
    return [dict(memory=one["memory"], expected=now(bridge, one["memory"])["tips"]) for one in made]


def test_scope_undo_after_earlier_edits(device):
    backend, bridge = device
    made = add(bridge, "Boats need varnish", "personal")
    edit(bridge, [row(made)], scopes_add=["work"], scopes_remove=["personal"])
    with memories._open(backend.workspace_dir, save=True) as store:
        detail = store.details(made["memory"])
        store.save(store.make(dict(memories._edit_entry(detail), value="Boats need new varnish", evidence="Boats need new varnish")))
    last = edit(bridge, here(bridge, made), scopes_add=["home"])
    history = bridge.record_history(made["memory"])
    assert next(h for h in history["history"] if h["revision"] == last["revision"])["can_undo"]
    undo(bridge, last["revision"])
    after = now(bridge, made["memory"])
    assert records.scopes_of(after) == ("work",) and after["text"] == "Boats need new varnish"


def test_undo_of_a_tag_undo_brings_the_tag_back(device):
    backend, bridge = device
    made = add(bridge, "Boats need varnish")
    tagged = edit(bridge, [row(made)], tags_add=["boats"])
    undone = undo(bridge, tagged["revision"])
    assert not now(bridge, made["memory"]).get("tags")
    undo(bridge, undone["revision"])
    assert now(bridge, made["memory"])["tags"] == ["boats"]


def test_bulk_undo_leaves_what_was_deleted_since(device):
    backend, bridge = device
    made = [add(bridge, f"Boat {n} is blue") for n in range(3)]
    tagged = edit(bridge, [row(m) for m in made], tags_add=["boats"])
    gone = made[0]["memory"]
    with memories._open(backend.workspace_dir, save=True) as store:
        entry = memories._edit_entry(store.details(gone))
        store.save(store.make(dict(kind="delete", memory=gone, scopes=list(records.scopes_of(entry)), parents=entry["parents"])))
    undo(bridge, tagged["revision"])
    left = bridge.record_overview()["memories"]
    assert len(left) == 2 and not any(m.get("tags") for m in left)


@pytest.mark.parametrize("stop_after", [0, 1])
def test_a_large_edit_that_was_interrupted_is_finished_or_never_happened(device, monkeypatch, stop_after):
    backend, bridge = device
    monkeypatch.setattr(memories, "_bulk_file", lambda folder, windows=False: 1)
    made = [add(bridge, f"Boat {n} is blue") for n in range(3)]
    activate, count = ledger.Store._activate, []

    def fail(self, *args, **kwargs):
        if len(count) == stop_after:
            raise OSError("disk trouble")
        count.append(1)
        return activate(self, *args, **kwargs)

    monkeypatch.setattr(ledger.Store, "_activate", fail)
    rows = [row(m) for m in made]
    assert bridge.record_edit_labels(rows, dict(tags_add=["boats"]), None, True)["status"] == "error"
    monkeypatch.setattr(ledger.Store, "_activate", activate)
    with memories._open(backend.workspace_dir, save=True):
        pass
    tags = [m.get("tags", []) for m in bridge.record_overview()["memories"]]
    assert tags == ([["boats"]] * 3 if stop_after else [[]] * 3)
    assert not memories.unfinished(backend.workspace_dir)


def test_access_to_a_scope_does_not_open_a_folder_that_differs_in_case(device):
    backend, bridge = device
    folder = backend.workspace_dir / "Recipes"
    folder.mkdir()
    (folder / "soup.md").write_text("# Soup\nThe secret is thyme.\n", encoding="utf-8")
    from aikb_app import legacy_markdown as notes
    assert not list(notes._files(backend.workspace_dir, "recipes"))
    assert not notes.is_legacy_note(backend.workspace_dir, backend.workspace_dir / "recipes" / "soup.md", {"recipes"})
    assert list(notes._files(backend.workspace_dir, "Recipes"))


def interrupted_share(device, monkeypatch, damage=lambda: None):
    """A large scope edit of which only the first file was saved before AIKB stopped."""
    backend, bridge = device
    monkeypatch.setattr(memories, "_bulk_file", lambda folder, windows=False: 1)
    made = [add(bridge, f"Boat {n} is blue") for n in range(3)]
    rows = [row(m) for m in made]
    changes = dict(scopes_add=["personal"])
    look = bridge.record_edit_labels(rows, changes, None, False)
    assert look["status"] == "ok", look
    activate, count = ledger.Store._activate, []

    def fail(self, *args, **kwargs):
        if count:
            raise OSError("disk trouble")
        count.append(1)
        return activate(self, *args, **kwargs)

    monkeypatch.setattr(ledger.Store, "_activate", fail)
    assert bridge.record_edit_labels(rows, changes, look["confirmation"], True)["status"] == "error"
    monkeypatch.setattr(ledger.Store, "_activate", activate)
    damage()
    with memories._open(backend.workspace_dir, save=True):
        pass
    return [m for m in bridge.record_overview()["memories"] if "personal" in records.scopes_of(m)]


def test_an_interrupted_share_is_finished_when_access_is_the_same(device, monkeypatch):
    assert len(interrupted_share(device, monkeypatch)) == 3
    assert not memories.unfinished(device[0].workspace_dir)


def test_an_interrupted_share_waits_when_access_changed_since(device, monkeypatch):
    backend, bridge = device
    shared = interrupted_share(device, monkeypatch, lambda: backend.set_assistant_access("gemini-cli", "read-only", ["personal"]))
    assert len(shared) == 1
    assert len(memories.unfinished(backend.workspace_dir)) == 1


def test_labels_that_change_nothing_are_no_error(device):
    backend, bridge = device
    made = add(bridge, "The boat is blue")
    edit(bridge, [row(made)], tags_add=["boats"])
    now = bridge.record_overview()["memories"][0]
    result = memories.set_tags(backend.workspace_dir, now["memory"], now["tips"], add=["boats"])
    assert result["status"] == "ok" and result["count"] == 0


def test_a_project_folder_that_differs_in_case_is_not_the_same_project(device):
    backend, bridge = device
    note = backend.workspace_dir / "work" / "projects" / "Secret" / "plan.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Plan\n\n## Budget\n\nTen boats.\n", encoding="utf-8")
    reader = memory_sources.Reader(backend.workspace_dir)
    assert reader.location("work/projects/Secret/plan.md")
    assert not reader.location("work/projects/secret/plan.md")


def test_renaming_a_folder_only_in_its_capitals_counts_at_once(device):
    from aikb_app import legacy_markdown as notes
    root = device[0].workspace_dir
    (root / "recipes").mkdir()
    (root / "recipes" / "soup.md").write_text("# Soup\nThyme.\n", encoding="utf-8")
    assert notes.is_legacy_note(root, root / "recipes" / "soup.md", {"recipes"})
    before = root.stat()
    (root / "recipes").rename(root / "Recipes")
    os.utime(root, ns=(before.st_atime_ns, before.st_mtime_ns))  # as a restore or sync tool may do
    assert not notes.is_legacy_note(root, root / "recipes" / "soup.md", {"recipes"})
    assert not list(notes._files(root, "recipes"))
