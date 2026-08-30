#!/usr/bin/env python3
"""Чистка проектов от артефактов по давности реальной работы над проектом.

Возраст проекта считается не по mtime папки (его дёргает любой фоновый
процесс), а по следам работы: git-индекс, дата последнего коммита, самый
свежий исходник мимо артефактов.

Перед удалением проверяется восстановимость (есть ли чем пересобрать) и
несохранённая работа: артефакт с git-репозиторием внутри, где есть
незакоммиченные правки или неотправленные коммиты, из плана исключается.
"""
import argparse
import os
import subprocess
import sys
import time

ARTIFACTS = {
    "node_modules": ("js-deps", "package.json", "npm/pnpm/bun install"),
    "target": ("rust-build", "Cargo.toml", "cargo build"),
    ".external": ("external-refs", None, "git clone заново"),
    "vendor": ("vendored", "composer.json", "composer install"),
}
# Внутрь этого не спускаемся: там чужие вложенные репозитории и артефакты.
PRUNE = {"node_modules", "target", ".external", "vendor", "dist", "build",
         ".git", ".turbo", ".next", "Pods", ".venv", "venv"}


def run(cmd, cwd=None):
    try:
        res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60)
        return res.stdout.strip() if res.returncode == 0 else ""
    except (subprocess.TimeoutExpired, OSError):
        return ""


def du_kb(path):
    out = run(["du", "-sk", path])
    return int(out.split()[0]) if out else 0


def scan(root):
    """Один проход: собирает и проекты (.git), и артефакты, не заходя внутрь них."""
    found = []
    names = ["-name", ".git"]
    for a in ARTIFACTS:
        names += ["-o", "-name", a]
    out = run(["find", root, "-type", "d", "("] + names + [")", "-prune", "-print"])
    for line in out.splitlines():
        found.append(line)
    return found


def newest_source(project, limit_depth=3):
    """Самый свежий исходник проекта мимо артефактов."""
    prune_expr = []
    for p in PRUNE:
        prune_expr += ["-name", p, "-o"]
    cmd = (["find", project, "-maxdepth", str(limit_depth), "("]
           + prune_expr[:-1] + [")", "-prune", "-o", "-type", "f", "-print"])
    newest = 0
    out = run(cmd)
    for path in out.splitlines()[:5000]:
        try:
            m = os.lstat(path).st_mtime
        except OSError:
            continue
        newest = max(newest, m)
    return newest


def last_activity(project):
    """Максимум из следов реальной работы над проектом."""
    marks = []
    gitdir = os.path.join(project, ".git")
    for f in ("index", "HEAD", "FETCH_HEAD", "ORIG_HEAD"):
        p = os.path.join(gitdir, f)
        if os.path.exists(p):
            try:
                marks.append(os.lstat(p).st_mtime)
            except OSError:
                pass
    ct = run(["git", "log", "-1", "--format=%ct"], cwd=project)
    if ct.isdigit():
        marks.append(int(ct))
    marks.append(newest_source(project))
    try:
        marks.append(os.lstat(project).st_mtime)
    except OSError:
        pass
    return max(marks) if marks else 0


def dirty_repo(path):
    """Есть ли внутри незакоммиченная или неотправленная работа."""
    if not os.path.isdir(os.path.join(path, ".git")):
        # Внутри артефакта могут лежать вложенные клоны.
        nested = run(["find", path, "-maxdepth", "2", "-name", ".git", "-type", "d"])
        repos = [os.path.dirname(p) for p in nested.splitlines()]
    else:
        repos = [path]
    problems = []
    for repo in repos:
        if run(["git", "status", "--porcelain"], cwd=repo):
            problems.append("%s: незакоммиченные правки" % os.path.basename(repo))
            continue
        unpushed = run(["git", "log", "--branches", "--not", "--remotes",
                        "--format=%h"], cwd=repo)
        if unpushed:
            problems.append("%s: %d неотправленных коммитов"
                            % (os.path.basename(repo), len(unpushed.splitlines())))
    return problems


def main():
    ap = argparse.ArgumentParser(description="чистка проектных артефактов по давности")
    ap.add_argument("--root", action="append", default=[])
    ap.add_argument("--node-modules-days", type=int, default=30)
    ap.add_argument("--target-days", type=int, default=15)
    ap.add_argument("--vendor-days", type=int, default=15)
    ap.add_argument("--external-always", action="store_true",
                    help=".external сносить независимо от возраста проекта")
    ap.add_argument("--min-mb", type=int, default=50)
    ap.add_argument("--plan", default="")
    args = ap.parse_args()

    roots = [os.path.expanduser(r) for r in (args.root or [
        "/opt/workspaces", "~/orca/projects", "~/orca/workspaces",
        "~/projects", "~/shadeq"])]
    now = time.time()

    entries = []
    for root in roots:
        if os.path.isdir(root):
            entries += scan(root)

    projects, artifacts = set(), []
    for path in entries:
        base = os.path.basename(path)
        if base == ".git":
            projects.add(os.path.dirname(path))
        elif base in ARTIFACTS:
            artifacts.append(path)

    # Артефакт или проект внутри другого артефакта самостоятельным не считается.
    art_sorted = sorted(artifacts)
    def inside_artifact(p):
        for a in art_sorted:
            if p != a and p.startswith(a + "/"):
                return True
        return False

    projects = sorted(p for p in projects if not inside_artifact(p))
    artifacts = [a for a in art_sorted if not inside_artifact(a)]

    ages = {}
    for p in projects:
        ages[p] = int((now - last_activity(p)) / 86400)

    def owner(path):
        best = None
        for p in projects:
            if path.startswith(p + "/") and (best is None or len(p) > len(best)):
                best = p
        return best

    rows, skipped = [], []
    for art in artifacts:
        size = du_kb(art)
        if size < args.min_mb * 1024:
            continue
        name = os.path.basename(art)
        kind, need, how = ARTIFACTS[name]
        proj = owner(art)
        age = ages.get(proj, None) if proj else None
        proj_name = os.path.basename(proj) if proj else "(вне проекта)"

        if name == ".external":
            threshold_ok = args.external_always or (age is not None and age > args.target_days)
            limit = "всегда" if args.external_always else "%dд" % args.target_days
        elif name == "node_modules":
            threshold_ok = age is not None and age > args.node_modules_days
            limit = "%dд" % args.node_modules_days
        elif name == "target":
            threshold_ok = age is not None and age > args.target_days
            limit = "%dд" % args.target_days
        else:
            threshold_ok = age is not None and age > args.vendor_days
            limit = "%dд" % args.vendor_days

        if not threshold_ok:
            skipped.append((size, art, proj_name, age, "работа свежее порога %s" % limit))
            continue

        # .external — внешние клоны для чтения, качаются заново; проверки не нужны.
        if name != ".external":
            # Восстановимость: нечем пересобрать — не трогаем.
            if need and proj and not os.path.exists(os.path.join(proj, need)):
                deep = run(["find", proj, "-maxdepth", "3", "-name", need,
                            "-not", "-path", "*/node_modules/*"])
                if not deep:
                    skipped.append((size, art, proj_name, age,
                                    "нет %s — нечем восстановить" % need))
                    continue

            problems = dirty_repo(art)
            if problems:
                skipped.append((size, art, proj_name, age,
                                "НЕСОХРАНЁННАЯ РАБОТА: " + "; ".join(problems[:3])))
                continue

        rows.append((size, art, proj_name, age, kind, how))

    rows.sort(reverse=True)
    print("ПРОЕКТОВ НАЙДЕНО: %d   ПОРОГИ: node_modules>%dд, target>%dд, vendor>%dд, .external=%s\n"
          % (len(projects), args.node_modules_days, args.target_days, args.vendor_days,
             "всегда" if args.external_always else "по порогу target"))

    print("К УДАЛЕНИЮ (%d)" % len(rows))
    print("%9s  %6s  %-16s  %-14s  %s" % ("РАЗМЕР", "ПРОСТОЙ", "ПРОЕКТ", "ТИП", "ПУТЬ"))
    total = 0
    for size, art, proj, age, kind, _ in rows:
        total += size
        print("%8.1fG  %5sд  %-16s  %-14s  %s"
              % (size / 1048576.0, age, proj[:16], kind, art))
    print("%8.1fG  ИТОГО\n" % (total / 1048576.0))

    if skipped:
        print("ПРОПУЩЕНО (%d)" % len(skipped))
        for size, art, proj, age, why in sorted(skipped, reverse=True):
            print("%8.1fG  %-16s  %s\n           %s"
                  % (size / 1048576.0, proj[:16], art, why))

    if args.plan:
        with open(args.plan, "w") as fh:
            fh.write("# Артефакты проектов, где давно не было работы.\n")
            for size, art, proj, age, kind, how in rows:
                fh.write("y\t%.1fG\t%s\tregen\t%s\t%s\n"
                         % (size / 1048576.0, age, kind, art))
        print("\nплан: %s" % args.plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
