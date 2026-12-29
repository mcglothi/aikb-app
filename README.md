# AIKB 2.0 source

This is the source of the AIKB 2.0 desktop app: one shared memory for your AI assistants, where you approve what goes in and who sees it.

It is open for review during the beta. Downloads, the website and the issue tracker are in [ai-knowledge-base](https://github.com/mcglothi/ai-knowledge-base).

- **Checking it before you trust it with your notes?** Read [START-HERE.md](START-HERE.md) and [SECURITY.md](SECURITY.md).
- **Found a problem?** [Open an issue](https://github.com/mcglothi/ai-knowledge-base/issues/new/choose). For a security problem, see [SECURITY.md](SECURITY.md).

## How this repository is made

I develop AIKB in a private repository and copy each release here with a script. `app/aikb_app` holds the same files that go into the released app, unchanged. For now I can't merge pull requests directly, but I read them, and I plan to move development here.

In the private repository, some of these files are assembled from older parts. That is why there are folders called `m1` to `m4`, and why a few comments mention places that aren't here.

## What's where

| Folder | What it holds |
| --- | --- |
| `app/aikb_app` | The app: Python, plus the window's HTML, CSS and JavaScript in `ui` |
| `app/tests` | The main tests |
| `core-tests` | Older tests for the parts in `m1` to `m4` |
| `legacy-compat` | The guard that stops AIKB 1.x tools from changing an upgraded folder, and its tests |
| `packaging` | How the Mac, Windows and Linux packages are built |

## Run the tests

You need Python 3.12 or newer, and Git.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements/test.txt
.venv/bin/python -m pytest app/tests
PY=$PWD/.venv/bin/python bash app/run_core_tests.sh
.venv/bin/python -m pytest legacy-compat/tests
```

Tests that need another system, such as Windows, or the search download are skipped. The window tests need Chrome or Chromium. The test that compares search with older versions isn't here, because it needs the private history. Neither are the checks I run on my own test computers.

## Run it from source

Install `requirements/build.txt`. Then, in the `app` folder:

```sh
python -c "from aikb_app.main import main; main()"
```

On Linux, the environment must also see your system's PyGObject: make it with `python3 -m venv --system-site-packages`.

Try it with a new, empty folder or a copy of your AIKB, not your only one.

## Build it

Install `requirements/build.txt` in a Python environment first.

- **Mac (Apple silicon):** `AIKB_BUILD_VENV=/path/to/venv bash packaging/macos/build.sh`. Use Python from python.org or uv: an app built with Homebrew's Python only runs on your macOS version or newer. You also need Xcode.
- **Windows:** `powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1 -Python C:\path\to\venv\Scripts\python.exe`. You also need Inno Setup 6. The script downloads MinGit from GitHub and checks its checksum. The installed app needs Microsoft's WebView2, which Windows 11 includes.
- **Linux:** `bash packaging/linux/build_in_guest.sh "$PWD" /path/to/venv`. You need GTK 3, WebKitGTK 4.1 and their Python bindings from your system, and an environment made with `--system-site-packages`. The folder `packaging/linux/controller` holds the installer's code. It also holds an early prototype of the app, which its tests use as a stand-in.

A build won't be identical to the released file, because the packages hold dates and, on a Mac, my signature.

## License

[MIT](LICENSE). The parts made by others are listed in [THIRD-PARTY.md](THIRD-PARTY.md).
