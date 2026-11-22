import argparse
import asyncio
import sys
from pathlib import Path

from .ipc.server import amain


def main() -> int:
    ap = argparse.ArgumentParser(prog="godotforge_runtime")
    ap.add_argument("--mode", choices=["serve", "demo", "eval", "credentials", "mcp"], default="serve",
                    help="serve: wait for tasks from the editor; demo: scripted M0 round trip (no model); "
                         "eval: M0 capability evaluation with the real model; "
                         "credentials: manage API keys in the OS credential store; "
                         "mcp: the MCP bridge an MCP client starts (stdio; needs --project)")
    ap.add_argument("--instance", default="default",
                    help="editor instance id; the discovery file is <data>/runtime/<instance>.json")
    ap.add_argument("--parent-pid", type=int, default=None,
                    help="editor process id; the Runtime exits when it dies or stays disconnected")
    ap.add_argument("--godot", type=Path, default=None,
                    help="the editor's Godot executable: validation runs project code with this fixed binary (M5)")
    ap.add_argument("--report", type=Path, default=None, help="demo/eval: write the JSON report here")
    ap.add_argument("--repeat", type=int, default=3, help="eval: runs per task")
    ap.add_argument("--project", type=Path, default=None, help="eval: Godot project root (to create eval scenes); mcp: the project to reach")
    cred = ap.add_mutually_exclusive_group()
    cred.add_argument("--set", metavar="NAME", help="credentials: prompt for NAME (no echo) and save it")
    cred.add_argument("--delete", metavar="NAME", help="credentials: remove NAME from the credential store")
    args = ap.parse_args()
    if args.mode == "credentials":
        from . import credentials
        action = "set" if args.set else "delete" if args.delete else "list"
        return credentials.cli(action, args.set or args.delete)
    if args.mode == "mcp":   # M9 (docs/design/MCP.md): stdout carries the protocol only
        if args.project is None:
            ap.error("--mode mcp needs --project <Godot project root>")
        from .mcp import bridge
        try:
            return asyncio.run(bridge.run(args.project))
        except KeyboardInterrupt:
            return 130
    try:
        import os
        if args.godot:                               # this process only; validation.godot_binary() reads it
            os.environ["GODOTFORGE_GODOT"] = str(args.godot)
        if os.environ.get("GODOTFORGE_NET_AUDIT"):   # acceptance runs only (M4 A-10): record every network attempt
            from .netaudit import install
            install(os.environ["GODOTFORGE_NET_AUDIT"])
        return asyncio.run(amain(args.mode, args.instance, args.report, args.repeat, args.project, args.parent_pid))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
