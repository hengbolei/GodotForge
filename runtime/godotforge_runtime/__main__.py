import argparse
import asyncio
import sys
from pathlib import Path

from .server import amain


def main() -> int:
    ap = argparse.ArgumentParser(prog="godotforge_runtime")
    ap.add_argument("--mode", choices=["serve", "demo", "eval"], default="serve",
                    help="serve: wait for tasks from the editor; demo: scripted M0 round trip (no model); "
                         "eval: M0 capability evaluation with the real model")
    ap.add_argument("--report", type=Path, default=None, help="demo/eval: write the JSON report here")
    ap.add_argument("--repeat", type=int, default=3, help="eval: runs per task")
    ap.add_argument("--project", type=Path, default=None, help="eval: Godot project root (to create eval scenes)")
    args = ap.parse_args()
    try:
        return asyncio.run(amain(args.mode, args.report, args.repeat, args.project))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
