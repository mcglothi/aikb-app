# Parts made by others

These aren't in this repository. The released app contains them, or downloads them when you ask. From rc.6 on, every package has a `LICENSES.txt` with the full license texts of the parts inside it. `packaging/licenses.py` writes it, and stops the build if a part has no text.

| Part | License | Used for |
| --- | --- | --- |
| [Python](https://www.python.org) | PSF-2.0 | Runs the app |
| [PyInstaller](https://pyinstaller.org) | GPL-2.0 or later, with an exception for the apps it builds | Builds the packages. Its small starter program is in the app |
| [pywebview](https://pywebview.flowrl.com) | BSD-3-Clause | The window |
| [Bottle](https://bottlepy.org) | MIT | Used by pywebview |
| [proxy_tools](https://pypi.org/project/proxy_tools/) | BSD-2-Clause | Used by pywebview |
| [PyObjC](https://pyobjc.readthedocs.io) | MIT | The window on a Mac |
| [Python.NET](https://pythonnet.github.io) | MIT | The window on Windows |
| [NumPy](https://numpy.org) | BSD-3-Clause and others | Search by meaning |
| [ONNX Runtime](https://onnxruntime.ai) | MIT | Search by meaning |
| [Tokenizers](https://github.com/huggingface/tokenizers) | Apache-2.0 | Search by meaning |
| [truststore](https://truststore.readthedocs.io) | MIT | Uses your system's certificates |
| [multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small) | MIT | The search model, downloaded only if you choose it. `semantic.py` also lists other models I tested, which the window doesn't offer |
| [MinGit](https://gitforwindows.org) with [Git Credential Manager](https://github.com/git-ecosystem/git-credential-manager) | GPL-2.0, MIT and others | Included on Windows, for people without Git. See `packaging/windows/GIT-NOTICE.txt` |

On Windows, the window uses Microsoft's WebView2, which is part of Windows 11. On Linux, the app uses the GTK, WebKitGTK and PyGObject from your system.
