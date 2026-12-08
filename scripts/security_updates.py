#!/usr/bin/env python3
"""The daily security update (.github/workflows/security-updates.yml, plan P14-22).

Each day the workflow scans `main` (the published `latest` image) and `develop` (the `develop`
image) and, when a fix exists, rebuilds: `main` gets a patch release (1.2.2 -> 1.2.3, never a
minor or major one) with only the security fixes, and `main` is then merged back into `develop`.
`develop` is never merged into `main` here. This script holds the logic the workflow's shell
steps call, so it can be tested:

    plan       read the scans, raise pinned Python packages that have a fix (backend/constraints.txt)
    decide     compare the published image with a fresh candidate build: what a rebuild fixes,
               and what still blocks a release (CI would fail on it)
    release    the release commit's files: next patch version, CHANGELOG section, Unraid listing
    unreleased CHANGELOG lines under [Unreleased] for fixes made on develop only
    merge-main merge origin/main into develop, settling CHANGELOG.md and the Unraid listing
    verify-changes  check the scan's patch (it comes from a job that ran third-party code)

What counts (owner 2026-12-08): HIGH or CRITICAL vulnerabilities in the image that have a fix,
any pip-audit finding, and npm audit findings of moderate or higher (the levels CI fails on).
Standard library only.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NPM_LEVELS = {"info": 0, "low": 1, "moderate": 2, "high": 3, "critical": 4}
SEVERITY_ORDER = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
_GHSA = re.compile(r"GHSA(?:-[0-9a-z]{4}){3}")


# ---- reading the scans ----

def norm(name: str) -> str:
    """PyPI names compare case-insensitively with -, _ and . the same."""
    return re.sub(r"[-_.]+", "-", name).lower()


def vkey(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", version))


def lowest_fix(installed: str, fixes: list[str]) -> str | None:
    """The smallest final release above the installed version (stays on the same line when it can)."""
    found = [f.strip() for f in fixes if re.fullmatch(r"\d+(\.\d+)*", f.strip())]
    newer = [f for f in found if vkey(f) > vkey(installed)]
    return min(newer, key=vkey) if newer else None


def trivy_findings(data: dict | None) -> list[dict]:
    """Trivy's JSON report as flat findings. kind: os (Debian), python, or the result type."""
    out = []
    for result in (data or {}).get("Results") or []:
        if result.get("Class") == "os-pkgs":
            kind = "os"
        elif result.get("Type") == "python-pkg":
            kind = "python"
        else:
            kind = result.get("Type") or result.get("Class") or "other"
        for v in result.get("Vulnerabilities") or []:
            out.append({"kind": kind, "id": v.get("VulnerabilityID", ""), "package": v.get("PkgName", ""),
                        "installed": v.get("InstalledVersion", ""), "fixed": v.get("FixedVersion") or "",
                        "severity": v.get("Severity", "")})
    return out


def pip_findings(data) -> list[dict]:
    """pip-audit's JSON (a list in old versions, {"dependencies": [...]} in current ones)."""
    deps = data.get("dependencies", []) if isinstance(data, dict) else (data or [])
    out = []
    for dep in deps:
        for v in dep.get("vulns") or []:
            aliases = [a for a in v.get("aliases") or [] if a]
            out.append({"package": dep.get("name", ""), "installed": dep.get("version", ""),
                        "id": v.get("id", ""), "aliases": aliases, "fixes": v.get("fix_versions") or []})
    return out


def npm_findings(data: dict | None) -> list[dict]:
    """npm audit's JSON (report version 2), moderate and higher only (CI's --audit-level)."""
    out = []
    for name, v in sorted(((data or {}).get("vulnerabilities") or {}).items()):
        if NPM_LEVELS.get(v.get("severity", ""), 0) < NPM_LEVELS["moderate"]:
            continue
        ids = sorted({m.group(0) for via in v.get("via") or [] if isinstance(via, dict)
                      for m in [_GHSA.search(via.get("url", ""))] if m})
        out.append({"package": name, "severity": v.get("severity", ""), "ids": ids})
    return out


def key(finding: dict) -> tuple[str, str, str]:
    return finding["kind"], finding["id"], norm(finding["package"]) if finding["kind"] == "python" else finding["package"]


def read_constraints(text: str) -> dict[str, tuple[str, str]]:
    """norm(name) -> (name as written, pinned version)."""
    pins = {}
    for line in text.splitlines():
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;#]+)", line.strip())
        if m:
            pins[norm(m.group(1))] = (m.group(1), m.group(2))
    return pins


def write_constraints(text: str, pins: list[dict]) -> str:
    wanted = {norm(p["package"]): p["to"] for p in pins}

    def swap(m: re.Match) -> str:
        to = wanted.get(norm(m.group(1)))
        return f"{m.group(1)}=={to}" if to else m.group(0)
    return re.sub(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;#]+)$", swap, text, flags=re.MULTILINE)


# ---- plan / decide ----

def plan(published: list[dict], pip: list[dict], npm: list[dict], constraints: str) -> tuple[dict, str]:
    """Which pins to raise; returns (plan, new constraints text)."""
    pinned = read_constraints(constraints)
    pins: dict[str, dict] = {}
    unfixable = []

    def want(package: str, current: str, fix: str, ids: list[str]) -> None:
        n = norm(package)
        entry = pins.setdefault(n, {"package": pinned[n][0], "from": current, "to": fix, "ids": []})
        if vkey(fix) > vkey(entry["to"]):
            entry["to"] = fix
        entry["ids"] = sorted(set(entry["ids"]) | {i for i in ids if i})

    for f in pip:
        n = norm(f["package"])
        fix = lowest_fix(f["installed"], f["fixes"])
        if n in pinned and fix:
            want(f["package"], pinned[n][1], fix, [f["id"], *f["aliases"][:1]])
        else:
            unfixable.append(f)  # not pinned (pip already installed the newest) or no fix yet
    for f in published:
        n = norm(f["package"])
        if f["kind"] == "python" and f["fixed"] and n in pinned:
            fix = lowest_fix(pinned[n][1], f["fixed"].split(","))
            if fix:
                want(f["package"], pinned[n][1], fix, [f["id"]])
    result = {"published": published, "pins": sorted(pins.values(), key=lambda p: norm(p["package"])),
              "pip_unfixable": unfixable, "npm_before": npm}
    return result, write_constraints(constraints, result["pins"])


def needs_candidate(p: dict) -> bool:
    """Only build and scan a fresh image when there is something a rebuild could fix."""
    return bool(any(f["fixed"] for f in p["published"]) or p["pins"] or p["npm_before"])


def _list(findings: list[dict], limit: int = 5) -> str:
    items = [f"{f['id']} in {f['package']}" for f in findings]
    more = f" and {len(items) - limit} more" if len(items) > limit else ""
    return ", ".join(items[:limit]) + more


def decide(p: dict, candidate: list[dict] | None, npm_after: list[dict]) -> dict:
    """What a rebuild fixes (published findings with a fix that the candidate no longer has) and
    what still blocks a release because CI's checks would fail on it."""
    pinned = {norm(x["package"]) for x in p["pins"]}
    cand_keys = {key(f) for f in candidate} if candidate is not None else None
    fixed = [f for f in p["published"] if f["fixed"] and cand_keys is not None and key(f) not in cand_keys]
    image = [f for f in fixed if not (f["kind"] == "python" and norm(f["package"]) in pinned)]
    left = {f["package"] for f in npm_after}
    npm = [f for f in p["npm_before"] if f["package"] not in left]
    still = [f for f in candidate or [] if f["fixed"]]
    unfixed = [f for f in (candidate if candidate is not None else p["published"]) if not f["fixed"]]
    blocked = []
    if still:
        blocked.append(f"after a fresh rebuild the image still has fixable HIGH/CRITICAL vulnerabilities "
                       f"(CI's image scan fails on them): {_list(still)}")
    if p["pip_unfixable"]:
        items = [f"{f['package']} {f['installed']} ({f['id']})" for f in p["pip_unfixable"]]
        blocked.append("pip-audit flags Python packages the automation can't fix (not pinned in "
                       "backend/constraints.txt, or no fixed release yet): " + ", ".join(items[:5]))
    if npm_after:
        items = [f"{f['package']} ({f['severity']})" for f in npm_after]
        blocked.append("npm audit still flags web UI packages after `npm audit fix`: " + ", ".join(items[:5]))
    return {"needed": bool(image or p["pins"] or npm), "blocked": blocked,
            "image": image, "pins": p["pins"], "npm": npm, "unfixed": unfixed}


# ---- what the notes say ----

def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _worst(findings: list[dict]) -> str:
    return max((f["severity"] for f in findings), key=lambda s: SEVERITY_ORDER.index(s) if s in SEVERITY_ORDER else -1)


def bullets(notes: dict) -> list[str]:
    out = []
    by_package: dict[tuple[str, str], list[dict]] = {}
    for f in notes["image"]:
        by_package.setdefault((f["kind"], f["package"]), []).append(f)
    for (kind, package), fs in sorted(by_package.items()):
        what = "Debian package" if kind == "os" else "Python package" if kind == "python" else f"{kind} package"
        ids = ", ".join(sorted({f["id"] for f in fs}))
        out.append(f"{what} {package} updated in the image ({ids}; {_worst(fs)}).")
    for p in notes["pins"]:
        out.append(f"{p['package']} {p['from']} → {p['to']} ({', '.join(p['ids'])}).")
    for f in notes["npm"]:
        ids = f"{', '.join(f['ids'])}; " if f["ids"] else ""
        out.append(f"Web UI package {f['package']} updated ({ids}{f['severity']}).")
    return out


def summary_parts(notes: dict) -> list[str]:
    parts = []
    os_pkgs = sorted({f["package"] for f in notes["image"] if f["kind"] == "os"})
    other = sorted({f["package"] for f in notes["image"] if f["kind"] != "os"})
    if os_pkgs:
        parts.append(f"Debian package fixes in the image ({', '.join(os_pkgs)})")
    if other:
        parts.append(f"updated packages in the image ({', '.join(other)})")
    parts += [f"{p['package']} {p['to']}" for p in notes["pins"]]
    if notes["npm"]:
        parts.append(f"web UI package updates ({', '.join(f['package'] for f in notes['npm'])})")
    return parts


def release_section(version: str, previous: str, date: str, notes: dict) -> str:
    summary = (f"Security update with no other changes since {previous}: {_and(summary_parts(notes))}. "
               f"Update by pulling `latest` (or `{version}`).")
    lines = "\n".join(f"- {b}" for b in bullets(notes))
    return f"## [{version}] - {date}\n\n{summary}\n\n### Security\n{lines}\n"


def report(branch: str, image: str, notes: dict) -> str:
    """Markdown for the job summary."""
    rows = [f"### {branch} (`{image}`)"]
    fixes = bullets(notes)
    rows += [f"- {b}" for b in fixes] or ["- Nothing to fix."]
    if notes["unfixed"]:
        rows.append(f"- No fix available yet (not a reason to rebuild): {_list(notes['unfixed'], 10)}")
    for reason in notes["blocked"]:
        rows.append(f"- **Blocked:** {reason}")
    verdict = ("blocked" if notes["blocked"] else "rebuild with the fixes" if notes["needed"] else "nothing to do")
    rows.append(f"\nResult: **{verdict}**")
    return "\n".join(rows) + "\n"


# ---- files of a release ----

def bump_patch(version: str) -> str:
    major, minor, patch = (int(x) for x in version.split("."))
    return f"{major}.{minor}.{patch + 1}"


def _sub_once(pattern: str, repl, text: str, what: str, flags: int = 0) -> str:
    new, n = re.subn(pattern, repl, text, count=1, flags=flags)
    if n != 1:
        raise SystemExit(f"couldn't find the version in {what}")
    return new


def insert_section(changelog: str, section: str) -> str:
    """Put a release section above the newest release (below [Unreleased] and anything in it)."""
    first = re.search(r"^## \[\d", changelog, re.MULTILINE)
    if first is None:
        return changelog.rstrip("\n") + "\n\n" + section
    return changelog[:first.start()] + section.rstrip("\n") + "\n\n" + changelog[first.start():]


def _unraid_template():
    spec = importlib.util.spec_from_file_location("unraid_template", ROOT / "scripts" / "unraid_template.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def refresh_unraid(root: Path) -> None:
    ut = _unraid_template()
    version, date, summary = ut.latest_release((root / "CHANGELOG.md").read_text(encoding="utf-8"))
    path = root / "unraid" / "woosarr.xml"
    path.write_text(ut.render(path.read_text(encoding="utf-8"), version, date, summary), encoding="utf-8")


def release(root: Path, notes: dict, date: str) -> tuple[str, str]:
    """Writes the release commit's files; returns (new version, its CHANGELOG section)."""
    init = root / "backend" / "woosarr" / "__init__.py"
    old = re.search(r'__version__ = "(\d+\.\d+\.\d+)"', init.read_text(encoding="utf-8")).group(1)
    new = bump_patch(old)
    q = re.escape(old)
    edits = [
        (init, rf'__version__ = "{q}"', f'__version__ = "{new}"', 0),
        (root / "backend" / "pyproject.toml", rf'^version = "{q}"$', f'version = "{new}"', re.MULTILINE),
        (root / "frontend" / "package.json", rf'"version": "{q}"', f'"version": "{new}"', 0),
        (root / "frontend" / "openapi.json", rf'("info":\s*\{{[^{{}}]*?"version":\s*"){q}"',
         lambda m: f'{m.group(1)}{new}"', 0),
    ]
    for path, pattern, repl, flags in edits:
        path.write_text(_sub_once(pattern, repl, path.read_text(encoding="utf-8"), path.name, flags), encoding="utf-8")
    # The lockfile names the version twice at the top (the root and packages[""]); dependencies come later.
    lock = root / "frontend" / "package-lock.json"
    text = lock.read_text(encoding="utf-8")
    for _ in range(2):
        text = _sub_once(rf'(\{{\s*"name":\s*"[^"]*",\s*"version":\s*"){q}"', lambda m: f'{m.group(1)}{new}"',
                         text, lock.name)
    lock.write_text(text, encoding="utf-8")
    section = release_section(new, old, date, notes)
    changelog = root / "CHANGELOG.md"
    changelog.write_text(insert_section(changelog.read_text(encoding="utf-8"), section), encoding="utf-8")
    plan_doc = root / "docs" / "action-plan.md"
    if plan_doc.exists():
        text = plan_doc.read_text(encoding="utf-8")
        text = re.sub(r"^- \*\*Version:\*\* \*\*[\d.]+\*\* \([\d-]+\)", f"- **Version:** **{new}** ({date})",
                      text, count=1, flags=re.MULTILINE)
        plan_doc.write_text(text, encoding="utf-8")
    refresh_unraid(root)
    return new, section


def add_unreleased(changelog: str, notes: dict) -> str:
    """Develop-only fixes go under [Unreleased] → ### Security (created at the end of the section)."""
    lines = "".join(f"- Automatic security update: {b}\n" for b in bullets(notes))
    if not lines:
        return changelog
    start = changelog.index("## [Unreleased]")
    nxt = re.search(r"^## \[", changelog[start + 1:], re.MULTILINE)
    end = start + 1 + nxt.start() if nxt else len(changelog)
    section = changelog[start:end].rstrip("\n")
    sec = re.search(r"^### Security\n", section, re.MULTILINE)
    if sec:
        after = re.search(r"^### ", section[sec.end():], re.MULTILINE)
        cut = sec.end() + after.start() if after else len(section)
        head = section[:cut].rstrip("\n") + "\n"
        section = head + lines + ("\n" + section[cut:] if after else "")
    else:
        section += "\n\n### Security\n" + lines
    return changelog[:start] + section.rstrip("\n") + "\n\n" + changelog[end:].lstrip("\n")


def merge_changelog(ours: str, theirs: str, version: str) -> str:
    """develop's CHANGELOG plus main's new release section (above develop's newest release)."""
    m = re.search(rf"^## \[{re.escape(version)}\] - .*?(?=^## \[|\Z)", theirs, re.MULTILINE | re.DOTALL)
    if m is None:
        raise SystemExit(f"main's CHANGELOG has no [{version}] section")
    if re.search(rf"^## \[{re.escape(version)}\]", ours, re.MULTILINE):
        return ours
    return insert_section(ours, m.group(0))


def merge_main(root: Path, version: str) -> bool:
    """Merge origin/main into the checked-out develop. CHANGELOG.md and the Unraid listing are
    settled here (they conflict on most merges); a conflict anywhere else stops with the list."""
    def git(*args, check=True):
        return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=check)

    if git("merge-base", "--is-ancestor", "origin/main", "HEAD", check=False).returncode == 0:
        return False
    git("merge", "--no-ff", "--no-commit", "origin/main", check=False)
    conflicts = git("diff", "--name-only", "--diff-filter=U").stdout.split()
    others = [c for c in conflicts if c not in ("CHANGELOG.md", "unraid/woosarr.xml")]
    if others:
        git("merge", "--abort")
        raise SystemExit("merging main into develop conflicts in: " + ", ".join(others))
    if git("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode != 0:
        raise SystemExit("git merge origin/main didn't start a merge")
    ours = git("show", "HEAD:CHANGELOG.md").stdout
    theirs = git("show", "origin/main:CHANGELOG.md").stdout
    (root / "CHANGELOG.md").write_text(merge_changelog(ours, theirs, version), encoding="utf-8")
    if "unraid/woosarr.xml" in conflicts:
        (root / "unraid" / "woosarr.xml").write_text(git("show", "HEAD:unraid/woosarr.xml").stdout, encoding="utf-8")
    refresh_unraid(root)
    git("add", "CHANGELOG.md", "unraid/woosarr.xml")
    git("commit", "-q", "-m", f"Merge security update {version} into develop")
    return True


# ---- checking the scan's changes ----

ALLOWED_CHANGES = {"backend/constraints.txt", "frontend/package.json", "frontend/package-lock.json"}


def verify_changes(root: Path) -> None:
    """The scan job runs third-party code (pip, npm), so the jobs that commit with the App's token
    check what its patch changes before committing it: only the pins and the npm manifests, no new
    Python packages, no new npm dependencies or scripts, and every npm package from the npm registry."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=True).stdout

    changed = set(git("diff", "--name-only", "HEAD").split())
    if changed - ALLOWED_CHANGES:
        raise SystemExit("the scan's patch changes files it mustn't: " + ", ".join(sorted(changed - ALLOWED_CHANGES)))
    if "backend/constraints.txt" in changed:
        old, new = git("show", "HEAD:backend/constraints.txt"), (root / "backend/constraints.txt").read_text()
        lines = [x for x in new.splitlines() if x.strip() and not x.startswith("#")]
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*==[0-9][0-9A-Za-z.+!-]*", x) for x in lines):
            raise SystemExit("backend/constraints.txt has a line that isn't a plain name==version pin")
        if set(read_constraints(old)) != set(read_constraints(new)):
            raise SystemExit("backend/constraints.txt gained or lost packages")
    if "frontend/package.json" in changed:
        old = json.loads(git("show", "HEAD:frontend/package.json"))
        new = json.loads((root / "frontend/package.json").read_text())
        sections = ("dependencies", "devDependencies")
        if {k: v for k, v in old.items() if k not in sections} != {k: v for k, v in new.items() if k not in sections} \
                or any(set(old.get(s, {})) != set(new.get(s, {})) for s in sections):
            raise SystemExit("frontend/package.json changed more than dependency versions")
    if "frontend/package-lock.json" in changed:
        lock = json.loads((root / "frontend/package-lock.json").read_text())
        bad = [name for name, pkg in (lock.get("packages") or {}).items()
               if pkg.get("resolved") and not pkg["resolved"].startswith("https://registry.npmjs.org/")]
        if bad:
            raise SystemExit("frontend/package-lock.json resolves packages outside the npm registry: " + ", ".join(bad[:5]))


# ---- command line ----

def _load(path: str | None):
    if not path:
        return None
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() and p.stat().st_size else None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("plan")
    a.add_argument("--trivy", required=True)
    a.add_argument("--pip-audit", required=True)
    a.add_argument("--npm-audit", required=True)
    a.add_argument("--constraints", required=True)
    a.add_argument("--out", required=True)
    a = sub.add_parser("decide")
    a.add_argument("--plan", required=True)
    a.add_argument("--candidate", default="")
    a.add_argument("--npm-after", required=True)
    a.add_argument("--branch", required=True)
    a.add_argument("--image", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--summary", required=True)
    a = sub.add_parser("release")
    a.add_argument("--notes", required=True)
    a.add_argument("--date", required=True)
    a.add_argument("--section-out", required=True)
    a = sub.add_parser("unreleased")
    a.add_argument("--notes", required=True)
    a = sub.add_parser("merge-main")
    a.add_argument("--version", required=True)
    sub.add_parser("verify-changes")
    args = ap.parse_args(argv)

    if args.cmd == "plan":
        constraints = Path(args.constraints)
        p, text = plan(trivy_findings(_load(args.trivy)), pip_findings(_load(args.pip_audit) or {}),
                       npm_findings(_load(args.npm_audit)), constraints.read_text(encoding="utf-8"))
        constraints.write_text(text, encoding="utf-8")
        Path(args.out).write_text(json.dumps(p, indent=2), encoding="utf-8")
        print(f"candidate={'true' if needs_candidate(p) else 'false'}")
    elif args.cmd == "decide":
        cand = _load(args.candidate)
        notes = decide(_load(args.plan), trivy_findings(cand) if cand is not None else None,
                       npm_findings(_load(args.npm_after)))
        Path(args.out).write_text(json.dumps(notes, indent=2), encoding="utf-8")
        Path(args.summary).write_text(report(args.branch, args.image, notes), encoding="utf-8")
        reason = "; ".join(notes["blocked"]).replace("\n", " ")[:900]
        print(f"needed={'true' if notes['needed'] else 'false'}")
        print(f"blocked={'true' if notes['blocked'] else 'false'}")
        print(f"reason={reason}")
    elif args.cmd == "release":
        version, section = release(ROOT, _load(args.notes), args.date)
        body = section.split("\n", 2)[2]  # the release notes without the heading
        Path(args.section_out).write_text(body, encoding="utf-8")
        print(f"version={version}")
    elif args.cmd == "unreleased":
        path = ROOT / "CHANGELOG.md"
        path.write_text(add_unreleased(path.read_text(encoding="utf-8"), _load(args.notes)), encoding="utf-8")
    elif args.cmd == "verify-changes":
        verify_changes(ROOT)
    elif args.cmd == "merge-main":
        print(f"merged={'true' if merge_main(ROOT, args.version) else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
