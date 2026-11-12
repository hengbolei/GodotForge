"""Entry point used by the editor plugin's RuntimeLauncher.

The plugin starts `<python> <repo>/runtime/run.py --instance ... --parent-pid ...`.
OS.create_process cannot set a working directory, so this script puts the
runtime package on sys.path itself."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from godotforge_runtime.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
