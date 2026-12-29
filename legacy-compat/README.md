# AIKB 1.x compatibility guard for the 2.0 trial

Use this optional guard on a disposable existing AIKB 1.x checkout before testing migration. It inserts marked checks into known 1.x tool entry points and preserves the existing hook registrations. Once the workspace is upgraded to 2.0 (format 3), these old tools can no longer change notes or memories. Search, the startup briefing, and messages, claims and handoffs between agents keep working, so other computers can be upgraded one at a time. On a computer that has 2.0 access rules, 1.x search stops: connect that assistant in the app. With an unknown or damaged format marker, the old tools refuse to write anything.

From the extracted folder, use Python 3:

```sh
python3 -B install.py --root /path/to/your/test-copy
python3 -B install.py --root /path/to/your/test-copy --apply
python3 -B install.py --root /path/to/your/test-copy --verify
```

The first command only previews changes. Apply the guard only after reviewing the plan. Restart the old MCP servers and assistant sessions after applying it. Inspect the changed scripts, and keep a recovery copy before migrating the workspace. `--remove` restores the marked changes if you need to roll back the guard itself.

Every device that can write into a migrated repository needs a verified guard, a 2.0 upgrade, or retirement of its write access before sync. A legacy program on an unpatched device can still write, and direct editor or Git actions remain subject to the user's filesystem and repository permissions. Before enabling sync, verify all old writers are stopped or compatible.
