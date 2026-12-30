# Start here

The app is about 24,000 lines of Python. These are the parts that matter most if you want to know whether to trust it.

## What happens to a memory

1. An assistant calls `aikb_remember`. `app/aikb_app/m1/mcp_adapter.py` holds the tools assistants get, and it takes the assistant's name from how it was started. An assistant can't change that name in a request, but AIKB doesn't check which program is really on the other end.
2. The text is checked for passwords, keys and instructions aimed at an assistant: `m1/screening.py`.
   Text from an assistant that looks like a password or key is refused, unless you turned the check off.
3. It waits in the Inbox: `inbox.py`. You approve, edit or reject it, unless you let that assistant save by itself.
4. An approved memory becomes a small file in your AIKB folder: `memory_store.py` and `storage/`.

## The questions worth asking

| Question | Where to look |
| --- | --- |
| What can an assistant read? | `m1/service.py` and `m1/mcp_adapter.py`. The list of who may see what is `.aikb/grants.json`, and `device_grants.py` keeps it out of Git. If you turn on "See what other sessions are doing", also `meld.py` and `meld_live.py` |
| What leaves my computer? | `record_sync.py`, `notes_sync.py` and `sync_frontend.py` (Sync), `remote_privacy.py` (is the repository private?), `github_setup.py`, `github_signin.py` and `fetch_copy.py` (GitHub), `updates.py` (update check and feedback form), `connections.py` (connection test), `semantic.py` (search download) |
| What does it change outside my AIKB folder? | `harnesses.py` (assistants' settings), `always_line.py` (one line in an instruction file), `old_guides.py` (old 1.x instructions) |
| Can an upgrade lose my notes? | `upgrade.py`, `convert.py`, and `tests/test_upgrade.py`, which stops the upgrade at each step |
| What does the update check send? | `updates.py` |
| How does it check and install an update? | `update_install.py` and `update_sign.py`. It only starts when you click Update now |
| Does it record what my assistants do? | `session_history.py`. Off until you turn it on. Then it keeps full copies of Claude Code and Codex sessions on your computer, compressed but not encrypted, with any passwords and tool output in them |
| Is there a server? | Only for search by meaning: `semantic.py` starts a small one that only your own computer can reach. It answers only programs that know its key, and AIKB sends it nothing until it has proven that it knows the key too. It stops after ten idle minutes |

## Good places to look for bugs

Sync between computers, going back after an upgrade, and the password check are the parts where a mistake would hurt most. I'd especially like other eyes on those.
