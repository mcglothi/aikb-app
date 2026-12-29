"""Same-subject controls and likely corrections for calibrating the auto-save check."""
import os
from pathlib import Path
from statistics import median
import tempfile
from time import perf_counter
from unittest.mock import patch

import pytest

from aikb_app import inbox, memory_similarity, memory_store, semantic
from aikb_app.m1.service import AikbM1Service
from aikb_app.storage.records import new_id


NEAR = [
    ("PREFER   EARLY walks?!", "Prefer early walks"),
    ("Port 3000", "Port 4000"),
    ("Use 8", "Use 9"),
    ("Use Alice", "Use Maya"),
    ("Do use it", "Do not use it"),
    ("Retry twice", "Retry once"),
    ("No peanuts", "Peanuts"),
    ("Use dark mode", "Do not use dark mode"),
    ("The support contact is Maya", "The support contact is Leo"),
    ("Primary owner Ada Lovelace", "Primary owner Grace Hopper"),
    ("Launch May 1", "Launch June 2"),
    ("The weekly sync moved to Tuesday", "The weekly sync moved to Thursday"),
    ("The trial ends on 2026-10-02", "The trial ends on 2026-10-12"),
    ("Set the oven to 180 C", "Set the oven to 190 C"),
    ("Keep the log files for three days", "Keep log files for four days"),
    ("The backup folder is on the removable drive", "The backup folder is on the external drive"),
    ("Rotate the backup drive every Friday", "Rotate our backup drive each Friday"),
    ("The berry jam recipe uses no added sugar", "The berry jam recipe uses added sugar"),
    ("Our preferred meeting time is 9:30 AM", "Our preferred meeting time is 9:45 AM"),
]

PARAPHRASES = [
    ("Schedule the workshop for the coming Monday", "Set up the workshop for next Monday"),
    ("The dog needs a dose every morning", "Give the dog its dose each morning"),
]

DIFFERENT = [
    ("Port numbers", "Port forwarding rules"),
    ("Coffee filters", "Coffee after lunch"),
    ("Charge laptop", "Replace laptop battery"),
    ("Mute alerts", "Archive old alerts"),
    ("Back up photos", "Share photos with family"),
    ("Book train tickets for Friday", "The train station closes early on Friday"),
    ("The garden hose is in the shed", "The seedlings need watering in the garden"),
    ("The project budget is due next Tuesday", "The project kickoff is in the main auditorium"),
    ("The support contact is Maya", "Maya prefers written feedback on the drafts"),
    ("Use blue ink in the lab notebook", "Order new ink cartridges for the office printer"),
    ("Rotate the backup drive every Friday", "The backup drive plugs into the rear USB port"),
    ("Keep logs in the shared folder", "The shared folder is read only on guest accounts"),
    ("The workshop starts at 9 AM", "Bring a printed agenda to the workshop"),
    ("Our favorite coffee is the Colombian roast", "The coffee grinder is stored above the sink"),
    ("Set the oven to 180 C", "Clean the oven racks with warm water"),
    ("Use dark mode on the tablet", "The tablet needs a different charging cable"),
    ("The weekly sync moved to Tuesday", "Send the weekly sync notes to the team"),
    ("The release branch requires code review", "The release branch is named oak"),
]


def matches(pair):
    saved, proposed = pair
    return memory_similarity.find(proposed, None, {"saved": ("work", saved, "", ("", False))}) == "saved"


@pytest.mark.parametrize("pair", NEAR)
def test_corrections_without_model(pair):
    assert matches(pair)
    assert matches(pair[::-1])


@pytest.mark.parametrize("pair", DIFFERENT)
def test_distinct_without_model(pair):
    assert not matches(pair)
    assert not matches(pair[::-1])


def benchmark():
    """Run directly to measure both modes with an already installed model."""
    near = NEAR + PARAPHRASES
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        workspace = root / "workspace"
        with patch.dict(os.environ, {"AIKB_APP_HOME": str(root / "app")}):
            memory_store.create_workspace(workspace)
            service = AikbM1Service(workspace, root / "stage")
            service.set_assistant_access("codex", mode="read-write", domains=["work"])
            service.set_assistant_auto_save("codex", True)
            with memory_store._open(workspace, save=True) as store:
                for start in range(0, 5000, 100):
                    entries = [dict(kind="add", memory=new_id(), scope="work",
                                    value=f"The garden inventory lists item {i} in drawer {i % 37}")
                               for i in range(start, start + 100)]
                    store.save(memory_store._make(store, *entries))
                assert len(store.recall({"work"}).values) == 5000

            probes = ("The garden inventory lists item 4999 in drawer 9",
                      "The garden inventory is backed up on removable media")
            for use_model in (False, True):
                if use_model and not semantic.installed():
                    print("With model: local model unavailable")
                    continue
                with patch.object(semantic, "installed", return_value=use_model):
                    print(f"{'With' if use_model else 'Without'} model: "
                          f"{sum(matches(p) for p in near)}/{len(near)} near, "
                          f"{sum(not matches(p) for p in DIFFERENT)}/{len(DIFFERENT)} different")
                    for probe in probes:
                        times = []
                        with patch.object(memory_similarity, "find", wraps=memory_similarity.find) as check:
                            for _ in range(5):
                                start = perf_counter()
                                result = inbox.propose(service, "codex", "work", probe)
                                times.append(1000 * (perf_counter() - start))
                                if result == ("Saved", False):
                                    row = next(r for r in inbox.review(service)[1] if r["text"] == probe)
                                    memory_store.delete(workspace, row["memory"])
                        assert check.call_count == 5
                        print(f"  {result[0]} in {median(times):.1f} ms median, {max(times):.1f} ms max")


if __name__ == "__main__":
    benchmark()
