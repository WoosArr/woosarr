"""The daily security update's logic (scripts/security_updates.py, plan P14-22)."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("security_updates", ROOT / "scripts" / "security_updates.py")
su = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(su)
_spec = importlib.util.spec_from_file_location("unraid_template", ROOT / "scripts" / "unraid_template.py")
ut = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ut)


def trivy(*vulns, cls="os-pkgs", typ="debian"):
    return {"Results": [{"Target": "x", "Class": cls, "Type": typ, "Vulnerabilities": [
        {"VulnerabilityID": v[0], "PkgName": v[1], "InstalledVersion": v[2], "FixedVersion": v[3],
         "Severity": v[4] if len(v) > 4 else "HIGH"} for v in vulns]}]}


def os_finding(cve, pkg, fixed="1.1", severity="HIGH"):
    return su.trivy_findings(trivy((cve, pkg, "1.0", fixed, severity)))[0]


CONSTRAINTS = "# pins\naiohttp==3.14.5\ncertifi==2026.10.19\nyarl==1.9.0\n"


class ParsingTests(unittest.TestCase):
    def test_lowest_fix_stays_on_the_line_and_skips_prereleases(self):
        self.assertEqual(su.lowest_fix("3.14.5", ["4.0.1", "3.14.6", "3.15.0rc1"]), "3.14.6")
        self.assertIsNone(su.lowest_fix("3.14.5", ["3.14.5", "3.14.4"]))
        self.assertIsNone(su.lowest_fix("1.0", []))

    def test_trivy_kinds(self):
        found = su.trivy_findings({"Results": [
            trivy(("CVE-1", "zlib1g", "1:1.3", "1:1.3+deb13u1"))["Results"][0],
            trivy(("GHSA-x", "aiohttp", "3.14.5", "3.14.6"), cls="lang-pkgs", typ="python-pkg")["Results"][0],
            {"Class": "lang-pkgs", "Type": "python-pkg"},  # no Vulnerabilities key
        ]})
        self.assertEqual([(f["kind"], f["package"], f["fixed"]) for f in found],
                         [("os", "zlib1g", "1:1.3+deb13u1"), ("python", "aiohttp", "3.14.6")])

    def test_pip_audit_both_formats(self):
        dep = {"name": "aiohttp", "version": "3.14.5",
               "vulns": [{"id": "GHSA-a", "fix_versions": ["3.14.6"], "aliases": ["CVE-9"]}]}
        for data in ({"dependencies": [dep, {"name": "woosarr", "skip_reason": "editable"}]}, [dep]):
            self.assertEqual(su.pip_findings(data), [{"package": "aiohttp", "installed": "3.14.5", "id": "GHSA-a",
                                                      "aliases": ["CVE-9"], "fixes": ["3.14.6"]}])

    def test_npm_moderate_and_up_with_advisory_ids(self):
        data = {"vulnerabilities": {
            "react-router": {"severity": "high", "via": [
                {"url": "https://github.com/advisories/GHSA-2rq8-3rm6-2w8f"}, "turbo-stream"]},
            "tiny": {"severity": "low", "via": []},
        }}
        self.assertEqual(su.npm_findings(data),
                         [{"package": "react-router", "severity": "high", "ids": ["GHSA-2rq8-3rm6-2w8f"]}])


class PlanTests(unittest.TestCase):
    def test_raises_pinned_packages_to_the_highest_needed_fix(self):
        pip = su.pip_findings({"dependencies": [
            {"name": "aiohttp", "version": "3.14.5", "vulns": [
                {"id": "GHSA-a", "fix_versions": ["3.14.6"], "aliases": []},
                {"id": "GHSA-b", "fix_versions": ["3.14.8", "4.0.0"], "aliases": ["CVE-2"]}]},
            {"name": "pytest", "version": "9.0.0", "vulns": [{"id": "GHSA-c", "fix_versions": [], "aliases": []}]},
        ]})
        image = su.trivy_findings(trivy(("CVE-7", "Yarl", "1.9.0", "1.9.4, 2.0.1"), cls="lang-pkgs", typ="python-pkg"))
        p, text = su.plan(image, pip, [], CONSTRAINTS)
        self.assertEqual([(x["package"], x["from"], x["to"]) for x in p["pins"]],
                         [("aiohttp", "3.14.5", "3.14.8"), ("yarl", "1.9.0", "1.9.4")])
        self.assertEqual(p["pins"][0]["ids"], ["CVE-2", "GHSA-a", "GHSA-b"])
        self.assertEqual(text, "# pins\naiohttp==3.14.8\ncertifi==2026.10.19\nyarl==1.9.4\n")
        self.assertEqual([f["package"] for f in p["pip_unfixable"]], ["pytest"])  # not pinned, no fix
        self.assertTrue(su.needs_candidate(p))

    def test_nothing_to_do_needs_no_build(self):
        unfixed = su.trivy_findings(trivy(("CVE-1", "libc6", "2.41", "")))
        p, text = su.plan(unfixed, [], [], CONSTRAINTS)
        self.assertEqual((p["pins"], text), ([], CONSTRAINTS))
        self.assertFalse(su.needs_candidate(p))


class DecideTests(unittest.TestCase):
    def plan(self, published=(), pins=(), npm=(), unfixable=()):
        return {"published": list(published), "pins": list(pins), "npm_before": list(npm),
                "pip_unfixable": list(unfixable)}

    def test_counts_only_what_the_fresh_image_fixes(self):
        fixed, stays, unfixed = os_finding("CVE-1", "zlib1g"), os_finding("CVE-2", "openssl"), os_finding("CVE-3", "libc6", "")
        notes = su.decide(self.plan([fixed, stays, unfixed]), [stays, unfixed], [])
        self.assertTrue(notes["needed"])
        self.assertEqual([f["id"] for f in notes["image"]], ["CVE-1"])
        self.assertEqual([f["id"] for f in notes["unfixed"]], ["CVE-3"])
        self.assertEqual(len(notes["blocked"]), 1)  # openssl still fixable: CI's image scan would fail
        self.assertIn("CVE-2 in openssl", notes["blocked"][0])

    def test_no_fix_in_the_fresh_image_means_no_rebuild(self):
        """An advisory whose fix isn't in Debian's archive yet mustn't cause a release a day."""
        unfixed = os_finding("CVE-3", "libc6", "")
        notes = su.decide(self.plan([unfixed]), None, [])
        self.assertEqual((notes["needed"], notes["blocked"]), (False, []))
        self.assertEqual([f["id"] for f in notes["unfixed"]], ["CVE-3"])

    def test_pins_and_npm(self):
        pin = {"package": "aiohttp", "from": "3.14.5", "to": "3.14.6", "ids": ["GHSA-a"]}
        py = su.trivy_findings(trivy(("GHSA-a", "aiohttp", "3.14.5", "3.14.6"), cls="lang-pkgs", typ="python-pkg"))
        npm = [{"package": "react-router", "severity": "high", "ids": ["GHSA-q"]},
               {"package": "vite", "severity": "moderate", "ids": []}]
        notes = su.decide(self.plan(py, [pin], npm), [], [npm[1]])
        self.assertTrue(notes["needed"])
        self.assertEqual(notes["image"], [])  # the pin reports it
        self.assertEqual([f["package"] for f in notes["npm"]], ["react-router"])
        self.assertIn("vite (moderate)", notes["blocked"][0])

    def test_unfixable_pip_finding_blocks(self):
        bad = {"package": "pytest", "installed": "9.0.0", "id": "GHSA-c", "aliases": [], "fixes": []}
        notes = su.decide(self.plan(unfixable=[bad]), None, [])
        self.assertFalse(notes["needed"])
        self.assertIn("pytest 9.0.0 (GHSA-c)", notes["blocked"][0])


NOTES = {
    "needed": True, "blocked": [], "unfixed": [],
    "image": [os_finding("CVE-1", "zlib1g", severity="CRITICAL"), os_finding("CVE-2", "zlib1g"),
              os_finding("CVE-3", "openssl")],
    "pins": [{"package": "aiohttp", "from": "3.14.5", "to": "3.14.6", "ids": ["GHSA-a"]}],
    "npm": [{"package": "react-router", "severity": "high", "ids": ["GHSA-q"]}],
}


class NotesTests(unittest.TestCase):
    def test_release_section(self):
        section = su.release_section("1.2.3", "1.2.2", "2026-12-09", NOTES)
        self.assertEqual(section, (
            "## [1.2.3] - 2026-12-09\n\n"
            "Security update with no other changes since 1.2.2: Debian package fixes in the image (openssl, zlib1g), "
            "aiohttp 3.14.6 and web UI package updates (react-router). Update by pulling `latest` (or `1.2.3`).\n\n"
            "### Security\n"
            "- Debian package openssl updated in the image (CVE-3; HIGH).\n"
            "- Debian package zlib1g updated in the image (CVE-1, CVE-2; CRITICAL).\n"
            "- aiohttp 3.14.5 → 3.14.6 (GHSA-a).\n"
            "- Web UI package react-router updated (GHSA-q; high).\n"))

    def test_unreleased_new_and_existing_security_subsection(self):
        notes = {**NOTES, "image": [], "npm": []}
        log = "# Changelog\n\n## [Unreleased]\n\n### Added\n- thing\n\n## [1.2.2] - 2026-12-08\n\nold\n"
        once = su.add_unreleased(log, notes)
        self.assertEqual(once, "# Changelog\n\n## [Unreleased]\n\n### Added\n- thing\n\n### Security\n"
                               "- Automatic security update: aiohttp 3.14.5 → 3.14.6 (GHSA-a).\n\n"
                               "## [1.2.2] - 2026-12-08\n\nold\n")
        log = "## [Unreleased]\n\n### Security\n- earlier\n\n### Fixed\n- bug\n\n## [1.2.2] - 2026-12-08\n"
        self.assertEqual(su.add_unreleased(log, notes),
                         "## [Unreleased]\n\n### Security\n- earlier\n"
                         "- Automatic security update: aiohttp 3.14.5 → 3.14.6 (GHSA-a).\n\n### Fixed\n- bug\n\n"
                         "## [1.2.2] - 2026-12-08\n")

    def test_merge_changelog_puts_mains_release_below_unreleased(self):
        main = "# C\n\n## [Unreleased]\n\n## [1.2.3] - 2026-12-09\n\nSecurity.\n\n## [1.2.2] - 2026-12-08\n\nold\n"
        dev = "# C\n\n## [Unreleased]\n\n### Added\n- new\n\n## [1.2.2] - 2026-12-08\n\nold\n"
        merged = su.merge_changelog(dev, main, "1.2.3")
        self.assertEqual(merged, "# C\n\n## [Unreleased]\n\n### Added\n- new\n\n## [1.2.3] - 2026-12-09\n\n"
                                 "Security.\n\n## [1.2.2] - 2026-12-08\n\nold\n")
        self.assertEqual(su.merge_changelog(merged, main, "1.2.3"), merged)  # already there


RELEASE_FILES = ["backend/woosarr/__init__.py", "backend/pyproject.toml", "frontend/package.json",
                 "frontend/openapi.json", "frontend/package-lock.json", "CHANGELOG.md", "unraid/woosarr.xml",
                 "docs/action-plan.md"]


class ReleaseTests(unittest.TestCase):
    def test_release_files(self):
        old = re.search(r'__version__ = "(.+)"', (ROOT / "backend/woosarr/__init__.py").read_text()).group(1)
        new = su.bump_patch(old)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for f in RELEASE_FILES:
                (root / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / f, root / f)
            version, _section = su.release(root, NOTES, "2026-12-09")
            self.assertEqual(version, new)
            self.assertIn(f'__version__ = "{new}"', (root / "backend/woosarr/__init__.py").read_text())
            self.assertIn(f'\nversion = "{new}"\n', (root / "backend/pyproject.toml").read_text())
            self.assertEqual(json.loads((root / "frontend/package.json").read_text())["version"], new)
            self.assertEqual(json.loads((root / "frontend/openapi.json").read_text())["info"]["version"], new)
            lock = json.loads((root / "frontend/package-lock.json").read_text())
            self.assertEqual((lock["version"], lock["packages"][""]["version"]), (new, new))
            self.assertIn(f"- **Version:** **{new}** (2026-12-09)", (root / "docs/action-plan.md").read_text())
            changelog = (root / "CHANGELOG.md").read_text()
            v, date, summary = ut.latest_release(changelog)
            self.assertEqual((v, date), (new, "2026-12-09"))
            self.assertTrue(summary.startswith(f"Security update with no other changes since {old}:"))
            self.assertLess(changelog.index("## [Unreleased]"), changelog.index(f"## [{new}]"),)
            self.assertLess(changelog.index(f"## [{new}]"), changelog.index(f"## [{old}]"))
            xml = (root / "unraid/woosarr.xml").read_text()
            self.assertIn("<Date>2026-12-09</Date>", xml)
            self.assertIn(f"### {new} (2026-12-09)", xml)
            # The lockfile's dependencies keep their own versions: only the two top entries change.
            before = (ROOT / "frontend/package-lock.json").read_text()
            after = (root / "frontend/package-lock.json").read_text()
            self.assertEqual(before.count(f'"version": "{old}"') - 2, after.count(f'"version": "{old}"'))


IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


class MergeMainTests(unittest.TestCase):
    """merge-main in a real repository: main has a security release, develop has unreleased work."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        (self.root / "unraid").mkdir()
        shutil.copy(ROOT / "unraid/woosarr.xml", self.root / "unraid/woosarr.xml")
        self.write("CHANGELOG.md", "# C\n\n## [Unreleased]\n\n## [1.2.2] - 2026-12-08\n\nRelease.\n")
        self.write("app.txt", "a\nb\nc\n")
        self.write("constraints.txt", "aiohttp==3.14.5\n")
        self.commit("1.2.2")
        self.git("branch", "develop")
        self.write("CHANGELOG.md", "# C\n\n## [Unreleased]\n\n## [1.2.3] - 2026-12-09\n\nSecurity update.\n\n"
                                   "## [1.2.2] - 2026-12-08\n\nRelease.\n")
        self.write("constraints.txt", "aiohttp==3.14.6\n")
        self.commit("security 1.2.3")
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.git("checkout", "-q", "develop")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        (self.root / name).write_text(text)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True,
                              env={**os.environ, **IDENTITY})

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def test_merges_and_settles_the_changelog(self):
        self.write("CHANGELOG.md", "# C\n\n## [Unreleased]\n\n### Added\n- new\n\n## [1.2.2] - 2026-12-08\n\nRelease.\n")
        self.write("app.txt", "a\nb\nc\nd\n")
        self.commit("feature")
        with mock.patch.dict(os.environ, IDENTITY):
            self.assertTrue(su.merge_main(self.root, "1.2.3"))
        self.assertEqual((self.root / "CHANGELOG.md").read_text(),
                         "# C\n\n## [Unreleased]\n\n### Added\n- new\n\n## [1.2.3] - 2026-12-09\n\n"
                         "Security update.\n\n## [1.2.2] - 2026-12-08\n\nRelease.\n")
        self.assertEqual((self.root / "constraints.txt").read_text(), "aiohttp==3.14.6\n")
        self.assertIn("<Date>2026-12-09</Date>", (self.root / "unraid/woosarr.xml").read_text())
        self.assertEqual(self.git("status", "--porcelain").stdout, "")
        self.assertEqual(self.git("log", "-1", "--format=%s").stdout.strip(), "Merge security update 1.2.3 into develop")
        self.git("merge-base", "--is-ancestor", "main", "HEAD")
        self.assertFalse(su.merge_main(self.root, "1.2.3"))  # already merged

    def test_other_conflicts_stop_and_leave_develop_alone(self):
        self.write("constraints.txt", "aiohttp==3.15.0\n")
        self.commit("develop's own pin")
        head = self.git("rev-parse", "HEAD").stdout
        with self.assertRaises(SystemExit) as cm, mock.patch.dict(os.environ, IDENTITY):
            su.merge_main(self.root, "1.2.3")
        self.assertIn("constraints.txt", str(cm.exception))
        self.assertEqual(self.git("rev-parse", "HEAD").stdout, head)
        self.assertEqual(self.git("status", "--porcelain").stdout, "")


class VerifyChangesTests(unittest.TestCase):
    """What the jobs holding the App's token accept from the scan's patch."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "backend").mkdir()
        (self.root / "frontend").mkdir()
        self.write("backend/constraints.txt", "# pins\naiohttp==3.14.5\n")
        self.write("frontend/package.json", json.dumps({"name": "ui", "scripts": {"build": "vite build"},
                                                        "dependencies": {"react": "^19.0.0"}}))
        self.write("frontend/package-lock.json", json.dumps({"packages": {
            "": {}, "node_modules/react": {"resolved": "https://registry.npmjs.org/react/-/react-19.0.0.tgz"}}}))
        self.write("app.py", "x = 1\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "x"], cwd=self.root, check=True, env={**os.environ, **IDENTITY})

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        (self.root / name).write_text(text)

    def test_pin_and_dependency_version_changes_pass(self):
        self.write("backend/constraints.txt", "# pins\naiohttp==3.14.6\n")
        self.write("frontend/package.json", json.dumps({"name": "ui", "scripts": {"build": "vite build"},
                                                        "dependencies": {"react": "^19.0.1"}}))
        su.verify_changes(self.root)

    def test_refuses_other_files_new_packages_scripts_and_foreign_tarballs(self):
        cases = [
            ("app.py", "x = 2\n", "mustn't"),
            ("backend/constraints.txt", "# pins\naiohttp==3.14.5\nevil==1.0\n", "gained or lost"),
            ("backend/constraints.txt", "# pins\naiohttp @ https://example.com/a.whl\n", "plain name==version"),
            ("frontend/package.json", json.dumps({"name": "ui", "scripts": {"build": "curl x | sh"},
                                                  "dependencies": {"react": "^19.0.0"}}), "more than dependency"),
            ("frontend/package-lock.json", json.dumps({"packages": {"node_modules/react": {
                "resolved": "https://example.com/react.tgz"}}}), "outside the npm registry"),
        ]
        for name, text, message in cases:
            with self.subTest(name=name, message=message):
                original = (self.root / name).read_text()
                self.write(name, text)
                with self.assertRaises(SystemExit) as cm:
                    su.verify_changes(self.root)
                self.assertIn(message, str(cm.exception))
                self.write(name, original)


FAKE_GH = """#!/usr/bin/env bash
# Stands in for gh: the PR's checks pass, the merge happens "on GitHub" (FAKE_MERGE, already pushed
# to origin, not in the checkout) and pr view reports its oid.
case "$1 $2" in
  "pr create") echo "https://github.com/o/r/pull/1" ;;
  "pr checks") echo '[{"name":"backend","bucket":"pass"},{"name":"frontend","bucket":"pass"},
                      {"name":"e2e","bucket":"pass"},{"name":"secret-scan","bucket":"pass"}]' ;;
  "pr merge") ;;
  "pr view") echo "$FAKE_MERGE" ;;
  api*) ;;
esac
"""


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs bash and jq")
class SecurityPrTests(unittest.TestCase):
    """scripts/security-pr.sh prints a merge commit the checkout can tag (1.2.4's release merged its
    pull request, then `git tag` failed with "bad object type": GitHub's merge commit wasn't fetched)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.env = {**os.environ, **IDENTITY}

        def git(cwd, *args):
            return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                                  env=self.env).stdout.strip()

        git(t, "init", "-q", "--bare", "-b", "main", "origin.git")
        git(t, "clone", "-q", "origin.git", "work")
        self.work = t / "work"
        git(self.work, "commit", "-q", "--allow-empty", "-m", "base")
        git(self.work, "push", "-q", "origin", "HEAD:main")
        git(self.work, "commit", "-q", "--allow-empty", "-m", "Security update 1.2.4")
        # GitHub's merge: another clone merges and pushes main; the work checkout never sees it.
        git(t, "clone", "-q", "origin.git", "github")
        git(t / "github", "commit", "-q", "--allow-empty", "-m", "Merge pull request #1")
        git(t / "github", "push", "-q", "origin", "main")
        self.merge = git(t / "github", "rev-parse", "HEAD")
        self.git = lambda *a: git(self.work, *a)
        bin_dir = t / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        (t / "body.md").write_text("x")
        self.env.update(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", FAKE_MERGE=self.merge,
                        GITHUB_REPOSITORY="o/r")

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self):
        return subprocess.run(["bash", str(ROOT / "scripts" / "security-pr.sh"), "main", "security/v1.2.4",
                               "Security update 1.2.4", str(Path(self.tmp.name) / "body.md")],
                              check=False, cwd=self.work, capture_output=True, text=True, env=self.env)

    def test_prints_a_merge_commit_the_checkout_can_tag(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), self.merge)
        self.git("tag", "-a", "v1.2.4", self.merge, "-m", "WooSarr 1.2.4")
        self.assertEqual(self.git("rev-parse", "v1.2.4^{commit}"), self.merge)

    def test_fails_if_the_merge_commit_is_not_on_the_base_branch(self):
        self.env["FAKE_MERGE"] = "1" * 40
        r = self.run_script()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertIn("isn't on origin/main", r.stderr)


if __name__ == "__main__":
    unittest.main()
