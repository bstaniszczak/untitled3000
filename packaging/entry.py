"""PyInstaller entry point of the installed app (see packaging/untitled3000.spec)."""

import sys

from untitled3000.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
