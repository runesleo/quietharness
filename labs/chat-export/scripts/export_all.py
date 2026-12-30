#!/usr/bin/env python3
"""Export local Claude, Codex, Cursor and Grok chats to Markdown."""
import argparse
import contextlib
import importlib
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

SOURCES = ("claude", "codex", "cursor", "grok")


def dest_root(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("ROOT cannot be empty")
    try:
        root = Path(value).expanduser()
    except RuntimeError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    for path in [root, *(root / source for source in SOURCES)]:
        if path.is_symlink():
            raise argparse.ArgumentTypeError(f"{path} is a symlink")
    if root.exists() and not root.is_dir():
        raise argparse.ArgumentTypeError(f"{root} is not a directory")
    return root


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--dry-run", action="store_true",
                        help="write no Markdown or watermarks; SQLite reads may create -wal/-shm files")
    parser.add_argument("--full", action="store_true", help="ignore watermarks and reprocess everything")
    parser.add_argument("--dest", metavar="ROOT", type=dest_root,
                        help="parent of the per-source folders (default: ~/.local/share/chat-export). "
                             "Individual exporters take the source folder itself.")
    parser.add_argument("--json", action="store_true", help="print one JSON summary instead of text")
    args = parser.parse_args(argv)

    from common import DEST_ROOT

    flags = []
    if args.dry_run:
        flags.append("--dry-run")
    if args.full:
        flags.append("--full")

    results = {}
    for source in SOURCES:
        options = flags.copy()
        if args.dest is not None:
            options.append(f"--dest={args.dest / source}")
        output = io.StringIO() if args.json else sys.stdout
        diagnostics = io.StringIO() if args.json else sys.stderr
        error = None
        try:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostics):
                status = importlib.import_module(f"export_{source}").main(options)
        except (Exception, SystemExit) as exc:
            status = 1
            error = f"{type(exc).__name__}: {exc}"
        result = results[source] = {"exit_code": status}
        if args.json:
            result["summary"] = output.getvalue().rstrip("\n")
            if diagnostics.getvalue():
                result["stderr"] = diagnostics.getvalue()
                sys.stderr.write(result["stderr"])
        if status:
            result["error"] = error or f"exited with status {status}"
            print(f"{source}: {result['error']}", file=sys.stderr)

    if args.json:
        print(json.dumps({"dry_run": args.dry_run, "full": args.full,
                          "dest": str(args.dest or DEST_ROOT), "sources": results}))
    return int(any(result["exit_code"] for result in results.values()))


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
