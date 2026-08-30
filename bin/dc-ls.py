#!/usr/bin/env python3
"""Мгновенный аналог `du -d1` по снапшоту — без обращения к диску."""
import argparse
import os
import sys
import time

DC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.path.expanduser("~")


def human(kb):
    v = float(kb)
    for unit in ("K", "M", "G", "T"):
        if v < 1024 or unit == "T":
            return "%.1f%s" % (v, unit)
        v /= 1024


def main():
    ap = argparse.ArgumentParser(description="содержимое пути по снапшоту")
    ap.add_argument("path", nargs="?", default=HOME)
    ap.add_argument("--snapshot", default=os.path.join(DC, "snapshots", "latest.tsv"))
    ap.add_argument("--depth", type=int, default=1)
    ap.add_argument("--min-mb", type=int, default=0)
    ap.add_argument("--top", type=int, default=50)
    args = ap.parse_args()

    base = os.path.normpath(os.path.expanduser(args.path)).rstrip("/")
    min_kb = args.min_mb * 1024
    now = time.time()
    rows = []
    with open(args.snapshot) as fh:
        for line in fh:
            f = line.rstrip("\n").split("\t", 2)
            if len(f) != 3:
                continue
            path = f[2]
            if path == base:
                print("%9s  %s  (всего)" % (human(int(f[0])), path))
                continue
            if not path.startswith(base + "/"):
                continue
            rel = path[len(base) + 1:]
            if rel.count("/") + 1 > args.depth:
                continue
            size = int(f[0])
            if size < min_kb:
                continue
            rows.append((size, int(f[1]), rel))

    if not rows:
        print("в снапшоте ничего нет под %s (или путь глубже DEPTH скана)" % base,
              file=sys.stderr)
        return 1
    rows.sort(reverse=True)
    print("%9s  %6s  %s" % ("РАЗМЕР", "ДНЕЙ", "ИМЯ"))
    for size, mtime, rel in rows[:args.top]:
        d = int((now - mtime) / 86400) if mtime else "?"
        print("%9s  %6s  %s" % (human(size), d, rel))
    return 0


if __name__ == "__main__":
    sys.exit(main())
