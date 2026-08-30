#!/usr/bin/env python3
"""Удаляет то, что помечено y в плане. По умолчанию — dry-run.

Реально удаляет только с --yes. Каждый запуск пишется в logs/.
"""
import argparse
import os
import subprocess
import sys
import time

DC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.path.expanduser("~")

# Эти пути не удаляются никогда и ни с какими флагами.
PROTECTED = set(os.path.normpath(p) for p in [
    "/", "/opt", "/opt/workspaces", "/Applications", "/Library", "/System", "/Users",
    HOME,
    os.path.join(HOME, "Documents"), os.path.join(HOME, "Desktop"),
    os.path.join(HOME, "Downloads"), os.path.join(HOME, "Library"),
    os.path.join(HOME, "Pictures"), os.path.join(HOME, "Movies"),
    os.path.join(HOME, "Music"), os.path.join(HOME, ".ssh"),
    os.path.join(HOME, ".gnupg"),
])


def load_roots():
    with open(os.path.join(DC, "config")) as fh:
        for line in fh:
            if line.startswith("ROOTS="):
                return [os.path.normpath(os.path.expandvars(os.path.expanduser(r)))
                        for r in line.split("=", 1)[1].strip().split(":") if r]
    return []


def avail_bytes():
    st = os.statvfs("/System/Volumes/Data")
    return st.f_bavail * st.f_frsize


def human(b):
    v = float(b)
    for unit in ("B", "K", "M", "G", "T"):
        if v < 1024 or unit == "T":
            return "%.1f%s" % (v, unit)
        v /= 1024


def check(path, safety, roots, allow_unsafe):
    """Возвращает причину отказа или None, если удалять можно."""
    if not path.startswith("/"):
        return "не абсолютный путь"
    norm = os.path.normpath(path)
    if norm != path.rstrip("/") and norm != path:
        return "путь не нормализован (.. или //)"
    if norm in PROTECTED:
        return "защищённый путь"
    if len([c for c in norm.split("/") if c]) < 2:
        return "слишком высокий уровень"
    # Строго внутри корня: сам корень удалить нельзя, только то, что под ним.
    if not any(norm.startswith(r + "/") for r in roots):
        return "вне ROOTS из config"
    if os.path.islink(norm):
        return "симлинк — удалять не будем"
    if not os.path.exists(norm):
        return "уже нет"
    if safety in ("data", "tool") and not allow_unsafe:
        return "статус '%s' требует --allow-unsafe" % safety
    return None


def main():
    ap = argparse.ArgumentParser(description="исполнение плана diskclean")
    ap.add_argument("plan")
    ap.add_argument("--yes", action="store_true", help="реально удалять (без флага — dry-run)")
    ap.add_argument("--allow-unsafe", action="store_true",
                    help="разрешить строки со статусом data/tool")
    args = ap.parse_args()

    roots = load_roots()
    if not roots:
        print("в config нет ROOTS", file=sys.stderr)
        return 1

    targets = []
    with open(args.plan) as fh:
        for lineno, line in enumerate(fh, 1):
            if line.startswith("#") or not line.strip():
                continue
            f = line.rstrip("\n").split("\t")
            if len(f) < 6:
                continue
            if f[0].strip().lower() not in ("y", "yes"):
                continue
            targets.append({"line": lineno, "size": f[1], "safety": f[3],
                            "cat": f[4], "path": f[5]})

    if not targets:
        print("в плане нет строк, помеченных y — нечего делать")
        return 0

    ok, rejected = [], []
    for t in targets:
        reason = check(t["path"], t["safety"], roots, args.allow_unsafe)
        (rejected if reason else ok).append((t, reason))

    for t, reason in rejected:
        print("ОТКАЗ  %-9s %s\n       причина: %s" % (t["size"], t["path"], reason))
    if rejected:
        print()

    mode = "УДАЛЯЮ" if args.yes else "DRY-RUN (реально удалить: --yes)"
    print("%s — %d путей" % (mode, len(ok)))
    for t, _ in ok:
        print("  %-9s %-8s %s" % (t["size"], t["safety"], t["path"]))

    if not args.yes:
        return 0

    before = avail_bytes()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    logpath = os.path.join(DC, "logs", "apply-%s.log" % stamp)
    failed = 0
    with open(logpath, "w") as log:
        log.write("plan=%s\nstarted=%s\navail_before=%d\n\n" % (args.plan, stamp, before))
        for t, _ in ok:
            # rm -rf под background QoS: не отбирает диск у интерактивной работы.
            cmd = ["/usr/sbin/taskpolicy", "-b", "rm", "-rf", "--", t["path"]]
            if not os.path.exists("/usr/sbin/taskpolicy"):
                cmd = ["rm", "-rf", "--", t["path"]]
            res = subprocess.run(cmd, capture_output=True, text=True)
            status = "ok" if res.returncode == 0 else "FAIL rc=%d %s" % (
                res.returncode, res.stderr.strip())
            if res.returncode != 0:
                failed += 1
            print("  %s  %s" % (status, t["path"]))
            log.write("%s\t%s\t%s\t%s\n" % (status, t["size"], t["cat"], t["path"]))
        after = avail_bytes()
        log.write("\navail_after=%d\nfreed=%d\nfailed=%d\n" % (after, after - before, failed))

    print("\nосвобождено: %s (свободно стало %s)" % (human(after - before), human(after)))
    if failed:
        print("с ошибкой: %d — см. %s" % (failed, logpath))
    print("лог: %s" % logpath)
    return 0


if __name__ == "__main__":
    sys.exit(main())
