#!/usr/bin/env python3
"""Разбирает снапшот по правилам: что за папка, сколько весит, когда трогали.

Ничего не удаляет. На выходе — отчёт в терминал и файл плана, в котором
проставляются пометки для dc-apply.
"""
import argparse
import fnmatch
import os
import sys
import time

DC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.path.expanduser("~")


def load_config():
    cfg = {}
    with open(os.path.join(DC, "config")) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            cfg[k.strip()] = v.strip()
    return cfg


class Rule:
    __slots__ = ("pattern", "category", "safety", "note", "by_path")

    def __init__(self, pattern, category, safety, note):
        self.by_path = pattern.startswith("/") or pattern.startswith("~")
        self.pattern = os.path.expanduser(pattern) if self.by_path else pattern
        self.category = category
        self.safety = safety
        self.note = note

    def matches(self, path, name):
        target = path if self.by_path else name
        return fnmatch.fnmatchcase(target, self.pattern)


def load_rules():
    rules = []
    with open(os.path.join(DC, "rules.conf")) as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = line.split("\t")
            parts = [p for p in parts if p != ""]
            if len(parts) < 3:
                print("rules.conf:%d: пропущено, нужны минимум 3 колонки через TAB"
                      % lineno, file=sys.stderr)
                continue
            rules.append(Rule(parts[0], parts[1], parts[2],
                              parts[3] if len(parts) > 3 else ""))
    return rules


def load_snapshot(path):
    rows = []
    with open(path) as fh:
        for line in fh:
            f = line.rstrip("\n").split("\t", 2)
            if len(f) != 3:
                continue
            try:
                rows.append((int(f[0]), int(f[1]), f[2]))
            except ValueError:
                continue
    return rows


def human(kb):
    v = float(kb)
    for unit in ("K", "M", "G", "T"):
        if v < 1024 or unit == "T":
            return "%.1f%s" % (v, unit)
        v /= 1024


def age_days(mtime, now):
    if not mtime:
        return -1
    return int((now - mtime) / 86400)


def short(path):
    return "~" + path[len(HOME):] if path.startswith(HOME + "/") else path


def classify(rows, rules):
    """Навешивает правило на каждый путь. Возвращает {path: rule}."""
    hit = {}
    for _, _, path in rows:
        name = os.path.basename(path)
        for rule in rules:
            if rule.matches(path, name):
                hit[path] = rule
                break
    return hit


def drop_nested(paths):
    """Оставляет только верхние пути: вложенный кандидат не считается отдельно,
    иначе суммы врут (dist внутри node_modules и т.п.)."""
    kept = []
    last = None
    for p in sorted(paths):
        if last is not None and p.startswith(last + "/"):
            continue
        kept.append(p)
        last = p
    return kept


def under_matched(path, matched):
    """Лежит ли путь внутри уже опознанного кандидата (или сам им является)."""
    cur = path
    while len(cur) > 1:
        if cur in matched:
            return True
        cur = os.path.dirname(cur)
    return False


def keep_deepest(paths):
    """Оставляет самые глубокие пути: если у узла есть потомок в списке,
    показывать надо потомка — вес осел там, а не в родителе."""
    ordered = sorted(paths)
    kept = []
    for i, p in enumerate(ordered):
        if i + 1 < len(ordered) and ordered[i + 1].startswith(p + "/"):
            continue
        kept.append(p)
    return kept


def find_hotspots(rows, sizes, matched, min_kb):
    """Точки, где реально лежит вес и правил на них нет.

    Узел интересен, если ни один его ребёнок не объясняет больше 60% размера:
    значит, спуск по «самой толстой ветке» здесь и обрывается. Из таких узлов
    оставляем самые глубокие — родители-обёртки навигации не помогают.
    """
    children = {}
    for _, _, path in rows:
        parent = os.path.dirname(path)
        if parent in sizes and parent != path:
            children.setdefault(parent, []).append(path)

    hot = []
    for path, size in sizes.items():
        if size < min_kb or under_matched(path, matched):
            continue
        kids = children.get(path, [])
        heaviest = max((sizes.get(k, 0) for k in kids), default=0)
        if heaviest < 0.6 * size:
            hot.append(path)
    return keep_deepest(hot)


def main():
    cfg = load_config()
    ap = argparse.ArgumentParser(description="разбор снапшота diskclean")
    ap.add_argument("--snapshot", default=os.path.join(DC, "snapshots", "latest.tsv"))
    ap.add_argument("--min-mb", type=int, default=int(cfg.get("MIN_MB", 200)))
    ap.add_argument("--top", type=int, default=int(cfg.get("TOP", 40)))
    ap.add_argument("--safety", default="", help="фильтр: regen,cache,tool,data,unknown")
    ap.add_argument("--category", default="", help="фильтр по категории")
    ap.add_argument("--path", default="", help="фильтр по префиксу пути")
    ap.add_argument("--plan", default="", help="куда записать план ('auto' — в plans/)")
    args = ap.parse_args()

    if not os.path.exists(args.snapshot):
        print("нет снапшота: %s — сначала ./bin/dc scan" % args.snapshot, file=sys.stderr)
        return 1

    now = time.time()
    min_kb = args.min_mb * 1024
    rows = load_snapshot(args.snapshot)
    sizes = {p: s for s, _, p in rows}
    mtimes = {p: m for _, m, p in rows}
    rules = load_rules()
    hit = classify(rows, rules)

    prefix = os.path.expanduser(args.path) if args.path else ""
    want_safety = set(s for s in args.safety.split(",") if s)
    candidates = []
    for path in drop_nested(hit.keys()):
        rule = hit[path]
        size = sizes.get(path, 0)
        if size < min_kb:
            continue
        if prefix and not path.startswith(prefix):
            continue
        if want_safety and rule.safety not in want_safety:
            continue
        if args.category and rule.category != args.category:
            continue
        candidates.append((size, path, rule))
    candidates.sort(reverse=True, key=lambda c: c[0])

    by_cat = {}
    for size, _, rule in candidates:
        agg = by_cat.setdefault(rule.category, [0, 0, rule.safety, rule.note])
        agg[0] += size
        agg[1] += 1

    print("снапшот: %s" % args.snapshot)
    meta = args.snapshot.replace(".tsv", ".meta")
    if os.path.exists(meta):
        with open(meta) as fh:
            info = dict(l.strip().split("=", 1) for l in fh if "=" in l)
        print("снят: %s | занято: %s | свободно: %s | обход: %ss"
              % (info.get("created", "?"), info.get("df_used", "?"),
                 info.get("df_avail", "?"), info.get("scan_seconds", "?")))
    print()

    print("СВОДКА ПО КАТЕГОРИЯМ (порог %d MB)" % args.min_mb)
    print("%9s  %5s  %-8s  %-16s  %s" % ("РАЗМЕР", "ШТУК", "СТАТУС", "КАТЕГОРИЯ", "ЧЕМ ВОССТАНОВИТЬ"))
    total = 0
    for cat, (size, count, safety, note) in sorted(by_cat.items(), key=lambda kv: -kv[1][0]):
        total += size
        print("%9s  %5d  %-8s  %-16s  %s" % (human(size), count, safety, cat, note))
    by_safety = {}
    for size, _, rule in candidates:
        by_safety[rule.safety] = by_safety.get(rule.safety, 0) + size
    safe = by_safety.get("regen", 0) + by_safety.get("cache", 0)
    print("%9s  всего в кандидатах" % human(total))
    print("%9s  из них regen+cache — сносится без потерь" % human(safe))
    for s in ("tool", "data", "unknown"):
        if by_safety.get(s):
            print("%9s  %s" % (human(by_safety[s]),
                               {"tool": "нужна команда инструмента, не rm",
                                "data": "данные — только осознанно",
                                "unknown": "надо разбирать глазами"}[s]))
    print()

    print("ТОП КАНДИДАТОВ")
    print("%9s  %6s  %-8s  %-16s  %s" % ("РАЗМЕР", "ДНЕЙ", "СТАТУС", "КАТЕГОРИЯ", "ПУТЬ"))
    for size, path, rule in candidates[:args.top]:
        d = age_days(mtimes.get(path, 0), now)
        print("%9s  %6s  %-8s  %-16s  %s"
              % (human(size), d if d >= 0 else "?", rule.safety, rule.category, short(path)))
    if len(candidates) > args.top:
        print("... ещё %d (--top больше)" % (len(candidates) - args.top))
    print()

    hot = find_hotspots(rows, sizes, set(hit.keys()), min_kb)
    hot.sort(key=lambda p: -sizes.get(p, 0))
    print("НЕОПОЗНАННОЕ ЖИРНОЕ (правил нет, вес осел здесь)")
    print("%9s  %6s  %s" % ("РАЗМЕР", "ДНЕЙ", "ПУТЬ"))
    for path in hot[:args.top]:
        d = age_days(mtimes.get(path, 0), now)
        print("%9s  %6s  %s" % (human(sizes[path]), d if d >= 0 else "?", short(path)))
    print()

    if args.plan:
        plan = args.plan
        if plan == "auto":
            plan = os.path.join(DC, "plans", "plan-%s.tsv"
                                % time.strftime("%Y%m%d-%H%M%S", time.localtime(now)))
        with open(plan, "w") as fh:
            fh.write("# ПЛАН УДАЛЕНИЯ. Поставь y в первой колонке — dc-apply удалит эту строку.\n")
            fh.write("# Всё, что не y, игнорируется. Проверь статус: data и tool просто так не сносят.\n")
            fh.write("# do\tразмер\tдней\tстатус\tкатегория\tпуть\n")
            for size, path, rule in candidates:
                fh.write("n\t%s\t%s\t%s\t%s\t%s\n"
                         % (human(size), age_days(mtimes.get(path, 0), now),
                            rule.safety, rule.category, path))
        print("план: %s" % plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
