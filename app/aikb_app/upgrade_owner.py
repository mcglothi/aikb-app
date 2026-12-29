"""The window's actions for upgrading a 1.x folder and going back. Assistants have no way to call these."""
import json
from pathlib import Path
import threading

from aikb_app import legacy_markdown, sync_frontend, upgrade
from aikb_app.backup_window import _backup_action
from aikb_app.m1.service import AikbM1Service

DONE = {"upgraded", "joined", "went_back"}
_looking = threading.Lock()  # two looks at once would both fetch, and Git refuses the second


def starts_with_upgrade(workspace):
    """Whether the window should open on the upgrade page."""
    if upgrade.pending(workspace):
        return True
    try:
        meta = json.loads((Path(workspace) / ".aikb/workspace.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        meta = {}
    except (OSError, ValueError):
        return False  # a damaged marker has its own message in the window
    return isinstance(meta, dict) and legacy_markdown.requires_upgrade(Path(workspace), meta)


class UpgradeOwner:
    def _upgrade_safety(self):
        return sync_frontend.check_safety(self.workspace_dir)

    @_backup_action
    def upgrade_look(self, back=False):
        """What would happen. Asking changes none of the person's files."""
        if upgrade.pending(self.workspace_dir):
            return dict(status="unfinished", message=upgrade.WORDS["unfinished"], folder=str(self.workspace_dir))
        with _looking:
            return dict(upgrade.preview(self.workspace_dir, safety=self._upgrade_safety, back=back is True), folder=str(self.workspace_dir))

    @_backup_action
    def upgrade_start(self, confirmation, back=False):
        if not isinstance(confirmation, str):
            return dict(status="changed", message=upgrade.WORDS["changed"])
        return self._upgrade_work(lambda: upgrade.run(self.workspace_dir, confirmation, safety=self._upgrade_safety,
                                                      back=back is True, step=self._step_callback()))

    @_backup_action
    def upgrade_finish(self):
        return self._upgrade_work(lambda: upgrade.resume(self.workspace_dir, step=self._step_callback()))

    @_backup_action
    def share_with_organization(self, organization, remote="origin"):
        """The person's own choice, for this repository and this computer."""
        return sync_frontend.agree_to_share(self.workspace_dir, organization, remote)

    def _upgrade_work(self, work):
        done, busy = self._run_worker(work)
        if busy is not None:
            return busy
        if done["status"] == "went_back":
            count, left = self.guides_all_back()
            done = dict(done, instructions=count, instructions_left=left)
        if done["status"] in DONE | {"already"}:
            old = getattr(self.m1, "note_warmup", None)
            self.m1 = AikbM1Service(self.workspace_dir, self.staging_dir)
            if old is not None:
                old.close()
                self.m1.note_warmup = legacy_markdown.NoteWarmup(self.m1)
        return done
