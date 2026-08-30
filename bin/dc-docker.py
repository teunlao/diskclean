#!/usr/bin/env python3
"""Чистка Docker по возрасту: всё, что не живое дольше N дней, — мусор.

Живым считается контейнер в running (независимо от того, когда запущен) и
контейнер, остановленный позже порога. Образы, занятые живыми контейнерами,
не трогаются никогда — даже если самому образу год.

rm -rf по данным Docker не применяется: место внутри виртуального диска
освобождают только команды Docker.
"""
import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone


def dock(*args):
    res = subprocess.run(["docker"] + list(args), capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError("docker %s: %s" % (" ".join(args), res.stderr.strip()))
    return res.stdout


def parse_ts(value):
    """Docker отдаёт RFC3339 с наносекундами — обрезаем до микросекунд."""
    if not value or value.startswith("0001-01-01"):
        return None
    v = value.replace("Z", "+00:00")
    if "." in v:
        head, _, tail = v.partition(".")
        frac, sign, off = tail, "", ""
        for s in ("+", "-"):
            if s in tail:
                frac, sign, off = tail.partition(s)[0], s, tail.partition(s)[2]
                break
        v = "%s.%s%s%s" % (head, frac[:6], sign, off)
    try:
        return datetime.fromisoformat(v)
    except ValueError:
        return None


def days_ago(dt, now):
    return int((now - dt).total_seconds() / 86400) if dt else 10 ** 6


def human(b):
    v = float(b)
    for unit in ("B", "K", "M", "G", "T"):
        if v < 1024 or unit == "T":
            return "%.1f%s" % (v, unit)
        v /= 1024


def main():
    ap = argparse.ArgumentParser(description="чистка Docker по возрасту")
    ap.add_argument("--days", type=int, default=90, help="порог в днях (по умолчанию 90)")
    ap.add_argument("--drop-image", action="append", default=[],
                    help="подстрока имени образа, который снести независимо от возраста")
    ap.add_argument("--yes", action="store_true", help="выполнять (без флага — dry-run)")
    args = ap.parse_args()

    now = datetime.now(timezone.utc)
    ids = [l for l in dock("ps", "-aq").split()]
    containers = []
    if ids:
        data = json.loads(dock("inspect", *ids))
        for c in data:
            state = c["State"]["Status"]
            finished = parse_ts(c["State"].get("FinishedAt", ""))
            started = parse_ts(c["State"].get("StartedAt", ""))
            idle = 0 if state == "running" else days_ago(finished or started, now)
            containers.append({
                "id": c["Id"][:12], "name": c["Name"].lstrip("/"),
                "image": c["Config"]["Image"], "state": state, "idle": idle,
                "mounts": [m.get("Name") for m in c.get("Mounts", []) if m.get("Name")],
            })

    dead = [c for c in containers if c["state"] != "running" and c["idle"] > args.days]
    alive = [c for c in containers if c not in dead]

    # Образы живых контейнеров неприкосновенны, чем бы ни был их возраст.
    keep_images = set()
    for c in alive:
        keep_images.add(c["image"])
    if alive:
        # Тег мог быть переназначен другому образу — держим и по хэшу.
        for line in dock("inspect", "--format", "{{.Image}}",
                         *[c["id"] for c in alive]).split():
            keep_images.add(line)

    # Размер берём из `docker images`, чтобы цифры сходились с `docker system df`:
    # inspect отдаёт размер контента, а не занятое место со всеми слоями.
    sizes = {}
    for line in dock("images", "--format", "{{.ID}}\t{{.Size}}", "--no-trunc").splitlines():
        iid, _, size = line.partition("\t")
        sizes[iid] = size

    img_ids = sorted(set(dock("images", "-q", "--no-trunc").split()))
    images = json.loads(dock("image", "inspect", *img_ids)) if img_ids else []
    drop_images, keep_report, unknown_age = [], [], []
    for im in images:
        tags = im.get("RepoTags") or ["<none>:<none>"]
        name = tags[0]
        created = parse_ts(im["Created"])
        age = days_ago(created, now) if created else None
        size = sizes.get(im["Id"], human(im["Size"]))
        forced = any(pat.lower() in t.lower() for t in tags for pat in args.drop_image)
        used = im["Id"] in keep_images or any(t in keep_images for t in tags)
        if used and not forced:
            keep_report.append((name, age, size, "занят живым контейнером"))
        elif forced:
            drop_images.append((im["Id"], name, age, size, "явно помечен мусором"))
        elif age is None:
            # Дата сборки нулевая (собран без метаданных). Возраст неизвестен —
            # это не то же самое, что «старый», поэтому сам не удаляю.
            unknown_age.append((im["Id"], name, size))
        elif age > args.days:
            drop_images.append((im["Id"], name, age, size, "%d дней" % age))
        else:
            keep_report.append((name, age, size, "моложе порога (%d дн)" % age))

    print("ПОРОГ: %d дней\n" % args.days)
    print("КОНТЕЙНЕРЫ НА СНОС (%d)" % len(dead))
    for c in dead:
        print("  %-32s %-28s простой %d дн" % (c["name"], c["image"], c["idle"]))
    print("\nОСТАЮТСЯ (%d)" % len(alive))
    for c in alive:
        mark = "running" if c["state"] == "running" else "простой %d дн" % c["idle"]
        print("  %-32s %-28s %s" % (c["name"], c["image"], mark))

    print("\nОБРАЗЫ НА СНОС (%d)" % len(drop_images))
    for _, name, _, size, why in sorted(drop_images, key=lambda i: i[1]):
        print("  %-52s %8s  %s" % (name[:52], size, why))
    print("\nОБРАЗЫ ОСТАЮТСЯ (%d)" % len(keep_report))
    for name, age, size, why in sorted(keep_report, key=lambda i: i[0]):
        print("  %-52s %8s  %s" % (name[:52], size, why))
    if unknown_age:
        print("\nВОЗРАСТ НЕИЗВЕСТЕН — решай сам, сношу только через --drop-image (%d)"
              % len(unknown_age))
        for _, name, size in unknown_age:
            print("  %-52s %8s" % (name[:52], size))

    if not args.yes:
        print("\nDRY-RUN. Выполнить: --yes")
        return 0

    print("\n--- выполняю ---")
    for c in dead:
        try:
            dock("rm", "-f", "-v", c["id"])
            print("контейнер удалён: %s" % c["name"])
        except RuntimeError as e:
            print("контейнер %s: %s" % (c["name"], e))
    for iid, name, _, _, _ in drop_images:
        try:
            dock("rmi", "-f", iid)
            print("образ удалён: %s" % name)
        except RuntimeError as e:
            print("образ %s: %s" % (name, e))
    for label, cmd in (("кэш сборки", ["builder", "prune", "-af"]),
                       ("висячие тома", ["volume", "prune", "-af"])):
        try:
            out = dock(*cmd)
            freed = [l for l in out.splitlines() if "Total reclaimed" in l]
            print("%s: %s" % (label, freed[0] if freed else "ok"))
        except RuntimeError as e:
            print("%s: %s" % (label, e))
    return 0


if __name__ == "__main__":
    sys.exit(main())
