#!/usr/bin/env python3
"""Дописывает mtime к выводу du. stdin: "size_kb\tpath" → stdout: "size_kb\tmtime\tpath"."""
import os
import sys


def main() -> int:
    skipped = 0
    out = sys.stdout
    for line in sys.stdin.buffer:
        try:
            row = line.decode("utf-8").rstrip("\n")
        except UnicodeDecodeError:
            skipped += 1
            continue
        size, tab, path = row.partition("\t")
        if not tab or not path.startswith("/"):
            skipped += 1
            continue
        try:
            mtime = int(os.lstat(path).st_mtime)
        except OSError:
            mtime = 0
        out.write("%s\t%d\t%s\n" % (size, mtime, path))
    if skipped:
        print("пропущено нечитаемых строк: %d" % skipped, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
