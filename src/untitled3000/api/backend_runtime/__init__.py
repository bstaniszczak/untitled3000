"""The runner of plugin backends (API 1.2.0) — see ``__main__.py`` in this folder.

The editor runs this folder as a script in the backend's own Python
(``python <this folder> --plugin-dir … --module …``), never imports it itself. Everything
here imports only the standard library and works on Python 3.10 or newer (checked with
basedpyright against 3.10; ``pyproject.toml``).
"""
