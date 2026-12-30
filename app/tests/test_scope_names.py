"""The owner's own scopes, their names, and one editor for tags and scopes."""
import json
import subprocess

from aikb_app import memory_store as memories, record_sync, scope_names
from test_scopes_tags import add, device, row  # noqa: F401


def edit(bridge, rows, **changes):
    shown = bridge.record_edit_labels(rows, changes)
    assert shown["status"] == "ok", shown
    return shown, bridge.record_edit_labels(rows, changes, shown["confirmation"], True)


def test_own_scope_is_seen_only_after_the_owner_allows_it(device):
    backend, bridge = device
    made = bridge.scope_add("Family & Home")
    assert made == dict(status="ok", scope="family-home")
    look = bridge.record_overview()
    assert look["scope_names"] == {"family-home": "Family & Home"} and look["own_scopes"] == ["family-home"]
    assert look["readers"]["family-home"] == [] and "family-home" in look["scopes"]
    saved = add(bridge, "The boiler is serviced in May", "family-home")
    assert backend.assistant_retrieve("codex", "boiler")["matches"] == []
    backend.set_assistant_access("codex", "read-only", ["work", "family-home"])
    assert bridge.record_overview()["readers"]["family-home"] == ["codex"]
    assert len(backend.assistant_retrieve("codex", "boiler")["matches"]) == 1
    assert bridge.scope_remove("family-home")["status"] == "error"
    _, moved = edit(bridge, [row(saved)], scopes_add=["work"], scopes_remove=["family-home"])
    assert moved["status"] == "ok"
    assert bridge.scope_remove("family-home") == dict(status="ok")
    look = bridge.record_overview()
    assert "family-home" not in look["own_scopes"] and "family-home" not in look["scopes"]
    # The old key is never used again: an assistant may still have access to it.
    assert bridge.scope_add("Family Home")["scope"] == "family-home-2"
    assert bridge.record_overview()["readers"]["family-home-2"] == []


def test_names_only_change_what_is_shown(device):
    backend, bridge = device
    saved = add(bridge, "Deploys are on Tuesday", "work")
    assert bridge.scope_rename("work", "Day job") == dict(status="ok")
    look = bridge.record_overview()
    assert look["scope_names"] == {"work": "Day job"} and look["memories"][0]["scope"] == "work"
    assert look["memories"][0]["tips"] == [saved["revision"]] and look["readers"]["work"] == ["codex"]
    assert bridge.scope_rename("work", "Office") == dict(status="ok")  # at once after the first
    assert bridge.record_overview()["scope_names"] == {"work": "Office"}
    for name in ("Personal", "office"):
        assert bridge.scope_add(name)["status"] == "error"
    assert bridge.scope_rename("personal", "OFFICE")["status"] == "error"
    for bad in ("", "  ", "a/b", "x" * 41, "a\u202eb", None, 7):
        assert bridge.scope_add(bad)["status"] == "error", bad
    assert bridge.scope_add("家族")["scope"] == "scope"
    assert bridge.scope_rename("nowhere", "Name")["status"] == "error"
    assert bridge.scope_remove("work")["status"] == "error"


def test_folder_names_are_not_reused_and_broken_files_are_ignored(device):
    backend, bridge = device
    root = backend.workspace_dir
    (root / "garden").mkdir()
    assert bridge.scope_add("Garden")["status"] == "error" or bridge.record_overview()["own_scopes"] == ["garden-2"]
    folder = root / scope_names.FOLDER
    folder.mkdir(exist_ok=True)
    good = dict(scope="boat", name="Boat", at="2026-01-01T00:00:00.000000Z")
    for n, raw in enumerate((b"{", b"[]", b"null", json.dumps(good | {"scope": "../x"}).encode(), json.dumps(good | {"name": "a\nb"}).encode(),
                             json.dumps(good | {"at": "later"}).encode(), json.dumps(good | {"more": 1}).encode())):
        name = "a" * 25 + "bcdefgh"[n] + ".json"
        (folder / name).write_bytes(raw)
        assert not scope_names.valid(scope_names.FOLDER + "/" + name, raw)
    assert "boat" not in scope_names.own(root) and bridge.record_overview()["status"] == "ok"
    (folder / ("b" * 26 + ".json")).write_bytes(json.dumps(good).encode())
    assert "boat" in scope_names.own(root)


def test_one_edit_changes_tags_and_scopes_and_one_undo_takes_both_back(device):
    backend, bridge = device
    a, b = add(bridge, "Alpha", "work", tags=["old"]), add(bridge, "Beta", "personal")
    shown, saved = edit(bridge, [row(a), row(b)], scopes_add=["personal"], tags_add=["Trip"], tags_remove=["old"])
    assert shown["moved"] and shown["changes"][a["memory"]]["gains"] == ["claude-code"]
    assert saved["status"] == "ok" and saved["count"] == 2 and saved["skipped"] == 0
    now = {m["memory"]: m for m in bridge.record_overview()["memories"]}
    assert now[a["memory"]]["scopes"] == ["personal", "work"] and now[a["memory"]]["tags"] == ["Trip"]
    assert now[b["memory"]]["scope"] == "personal" and now[b["memory"]]["tags"] == ["Trip"]
    look = bridge.record_preview_undo(saved["revision"])
    assert bridge.record_undo(saved["revision"], look["confirmation"])["status"] == "ok"
    now = {m["memory"]: m for m in bridge.record_overview()["memories"]}
    assert now[a["memory"]].get("scopes", ["work"]) == ["work"] and now[a["memory"]]["tags"] == ["old"]
    assert not now[b["memory"]].get("tags")


def test_editor_refuses_what_it_should_and_skips_doubles_in_bulk(device):
    backend, bridge = device
    one, two = add(bridge, "Same words", "work"), add(bridge, "Same words", "personal")
    other = add(bridge, "Other words", "work")
    assert bridge.record_edit_labels([row(one)], dict(scopes_remove=["work"]))["status"] == "error"
    for bad in (dict(scopes_add=["Not Valid"]), dict(scopes_add=["work"], scopes_remove=["work"]), dict(tags_add=["a"], tags_remove=["A"]), dict(more=1), []):
        assert bridge.record_edit_labels([row(one)], bad)["status"] == "error", bad
    change = dict(scopes_add=["personal"], scopes_remove=["work"])
    unseen = bridge.record_edit_labels([row(one)], change, None, True)
    assert unseen["status"] == "confirmation_required"
    assert bridge.record_edit_labels([row(one)], change, unseen["confirmation"], True)["status"] == "error"
    _, saved = edit(bridge, [row(one), row(other)], **change)
    assert (saved["count"], saved["skipped"]) == (1, 1)
    now = {m["memory"]: m["scope"] for m in bridge.record_overview()["memories"]}
    assert now == {one["memory"]: "work", two["memory"]: "personal", other["memory"]: "personal"}


def test_sync_takes_scope_files_and_nothing_else_from_that_folder(device):
    backend, bridge = device
    root = backend.workspace_dir
    bridge.scope_add("Boat")
    (root / scope_names.FOLDER / "note.txt").write_text("not ours")
    (root / scope_names.FOLDER / ("c" * 26 + ".json")).write_text('{"scope": "x"}')
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    found = record_sync._ours(record_sync._Repo(root), memories._store(root))
    taken = [p for p in found if p.startswith(scope_names.FOLDER)]
    assert len(taken) == 1 and scope_names.valid(taken[0], (root / taken[0]).read_bytes())


def test_a_broken_file_stops_nothing_and_a_fast_clock_does_not_win(tmp_path):
    import json
    from aikb_app import scope_names
    folder = tmp_path / scope_names.FOLDER
    (folder / ("a" * 26 + ".json")).mkdir(parents=True)
    try:
        (folder / "x.json").symlink_to(tmp_path / "nowhere")
    except OSError:
        pass  # Windows without the right to make links
    (folder / ("b" * 26 + ".json")).write_text(json.dumps(dict(scope="trips", name="Trips", at="2026-99-99T99:99:99.000000Z")))
    (folder / ("z" * 26 + ".json")).write_text(json.dumps(dict(scope="garden", name="Garden", at="2099-01-01T00:00:00.999999Z")))
    assert scope_names.read(tmp_path) == {"garden": "Garden"}
    for n in range(8):
        scope_names.rename(tmp_path, "garden", f"Garden {n}", {"garden"})
        assert scope_names.read(tmp_path)["garden"] == f"Garden {n}"
