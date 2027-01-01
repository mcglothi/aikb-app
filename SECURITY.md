# Security

## Reporting a problem

Please don't put a security problem in a public issue. On this repository's **Security** tab, choose **Report a vulnerability**. The report stays private between you and the people who run this repository.

I'll make every effort to reply quickly. AIKB is in beta, and only the newest release gets fixes.

## What AIKB does not protect against

**An assistant that can read your files can read your AIKB folder.** Your notes and memories are plain files. The access settings limit what an assistant gets through AIKB. They don't stop a program that already has access to your files or a terminal, as most coding assistants do. Such a program could also change those files, including the list of who may see what. To keep something from an assistant like that, use its own permission settings, a separate user account, or don't store it in AIKB.

Also:

- **Anything running as you can do what you can do.** AIKB doesn't encrypt your folder. Use your system's disk encryption.
- **The password check misses things.** It looks for common shapes of passwords and keys. Don't rely on it, and don't store secrets in AIKB.
- **Approved text can still mislead an assistant.** AIKB looks for text that tries to give assistants orders, but it can't catch everything. Read what you approve.
- **Your topics don't limit live sessions.** If you turn on "See what other sessions are doing" for an assistant, it also gets parts of recent requests and answers, and names of changed files, from Claude Code and Codex sessions of the last day, whatever project they are in. It's off by default.
- **The history copy is a full copy.** If you turn it on, sessions are kept with everything in them, including passwords and tool output, compressed but not encrypted.
- **The name of an assistant is a label.** AIKB trusts the name it was started with. Another program on your computer could use the same name.
- **Deleting a memory doesn't erase it.** It can stay in your Git history and backups.
- **With Sync, your repository's host can read what you sync:** notes, memories, messages and progress reports. So can everyone who has access to the repository.
- **Sync uploads your Git history as it is.** AIKB checks what it adds, but it doesn't scan older commits. A password you committed earlier goes along. Files over 2 MB aren't checked for passwords, so automatic sync leaves them for you.
- **What an assistant reads goes to its AI company,** unless you run the model yourself.
- **Windows and Linux don't recognize the packages as signed.** The Mac app is signed and checked by Apple. For a first install on Windows or Linux, compare the checksums on the release page.

## What AIKB does

- It gives an assistant no memories or notes until you allow it, and you choose the topics.
- When you type text that looks like a password or key, it asks before saving. The same text from an assistant is refused. You can change this in Settings, or turn the check off.
- Before an upload it asks the host whether the repository is private. If it can't tell, it doesn't upload. If an organization owns the repository, it asks you first, because all its members may be able to read it. It doesn't list who has access.
- Automatic sync asks the host again before each upload. It uploads new and changed notes without asking you, unless you choose to select them yourself. It leaves files that may contain a password for you, but no check finds every password. You can switch it to "only when I select Sync now".
- It keeps the access list out of new Git commits, and refuses to sync while Git tracks that file.
- When you click Update now, it checks the new version before installing it. On a Mac, it must carry my Apple signature and be accepted by macOS. On Windows and Linux, the list of checksums must carry my signature, and the download must match it. The public key is in `update_sign.py`. The Fedora package and some Mac installs send you to the download page instead.
- It checks the search download against a checksum in the source.
- It collects no usage data. It connects to:
  - your Git host, when you use Sync (by itself on your schedule, if automatic sync is on), sign in, or set up a repository
  - GitHub, when you bring your AIKB to a second computer (it looks through your repositories for one that holds an AIKB), check for or install updates, or test the connection
  - Hugging Face, when you download the search model
- The feedback button opens a form on GitHub in your browser. The address holds your AIKB version, system version and type of processor, and you decide whether to send it.
- A support file, which you make yourself, lists your assistants and what they may see.
