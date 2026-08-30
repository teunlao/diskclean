#!/usr/bin/env python3
"""Приложения по дате последнего ЗАПУСКА.

Spotlight (kMDItemLastUsedDate) на этой машине не отвечает, поэтому запуск
определяется по времени доступа к исполняемому файлу внутри бандла — оно
обновляется, когда бинарник читают для запуска. Для устойчивости берётся
максимум с mtime следов приложения в ~/Library (настройки, saved state,
контейнер): они обновляются при выходе из приложения.

mtime самого .app не используется — его двигают автообновления, а не запуск.
"""
import argparse
import glob
import os
import plistlib
import subprocess
import sys
import time

HOME = os.path.expanduser("~")


def bundle_info(app):
    plist = os.path.join(app, "Contents", "Info.plist")
    try:
        with open(plist, "rb") as fh:
            data = plistlib.load(fh)
        return data.get("CFBundleExecutable"), data.get("CFBundleIdentifier")
    except Exception:
        return None, None


def newest(paths):
    best = 0
    for p in paths:
        try:
            st = os.lstat(p)
            best = max(best, st.st_mtime, st.st_atime)
        except OSError:
            continue
    return best


def last_launch(app):
    exe, bid = bundle_info(app)
    marks = []
    if exe:
        f = os.path.join(app, "Contents", "MacOS", exe)
        try:
            marks.append(os.lstat(f).st_atime)
        except OSError:
            pass
    if bid:
        marks.append(newest([
            os.path.join(HOME, "Library/Preferences", bid + ".plist"),
            os.path.join(HOME, "Library/Saved Application State", bid + ".savedState"),
            os.path.join(HOME, "Library/Containers", bid),
            os.path.join(HOME, "Library/HTTPStorages", bid),
        ]))
    return max(marks) if marks else 0


def du_kb(path):
    try:
        out = subprocess.run(["du", "-sk", path], capture_output=True,
                             text=True, timeout=180).stdout
        return int(out.split()[0])
    except Exception:
        return 0


def main():
    ap = argparse.ArgumentParser(description="приложения по дате последнего запуска")
    ap.add_argument("--min-mb", type=int, default=50)
    ap.add_argument("--unused-days", type=int, default=90)
    args = ap.parse_args()

    # В /Applications лежит симлинк Applications -> /Applications, из-за него
    # один и тот же бандл виден дважды. Дедупликация по реальному пути.
    found = (glob.glob("/Applications/*.app")
             + glob.glob(os.path.join(HOME, "Applications/*.app"))
             + glob.glob("/Applications/*/*.app")
             + glob.glob("/Applications/*/*/*/*.app"))
    seen, apps = set(), []
    for a in sorted(found):
        real = os.path.realpath(a)
        if real in seen:
            continue
        seen.add(real)
        apps.append(real)  # только реальный путь: через симлинк удалять нельзя
    now = time.time()
    rows = []
    for app in apps:
        size = du_kb(app)
        if size < args.min_mb * 1024:
            continue
        ts = last_launch(app)
        days = int((now - ts) / 86400) if ts else None
        rows.append((size, days, app))

    unused = [r for r in rows if r[1] is None or r[1] > args.unused_days]
    live = [r for r in rows if r not in unused]

    print("НЕ ЗАПУСКАЛИСЬ ДОЛЬШЕ %d ДНЕЙ\n" % args.unused_days)
    print("%9s  %9s  %s" % ("РАЗМЕР", "ПРОСТОЙ", "ПРИЛОЖЕНИЕ"))
    total = 0
    for size, days, app in sorted(unused, reverse=True):
        total += size
        print("%8.2fG  %8s  %s" % (size / 1048576.0,
                                   ("%dд" % days) if days is not None else "?", app))
    print("\n%8.2fG  СУММАРНО В НЕИСПОЛЬЗУЕМЫХ\n" % (total / 1048576.0))

    print("ЗАПУСКАЛИСЬ ЗА ПОСЛЕДНИЕ %d ДНЕЙ\n" % args.unused_days)
    print("%9s  %9s  %s" % ("РАЗМЕР", "ПРОСТОЙ", "ПРИЛОЖЕНИЕ"))
    for size, days, app in sorted(live, reverse=True):
        print("%8.2fG  %8s  %s" % (size / 1048576.0, "%dд" % days, app))
    return 0


if __name__ == "__main__":
    sys.exit(main())
