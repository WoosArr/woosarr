"""Admin 'Remove libraries' (live: removing access from friendly_fred did nothing,
because the old button only removed manual grants and they had none).

Since P14-17 the removal is recorded and carried out by the sync in the background, like
adding a manual grant: request_removal() answers at once, the next run writes Plex."""

import unittest

from sqlalchemy import select

from tests.helpers import AppHarness
from tests.test_invite_unlink import Base
from woosarr.core import app_settings
from woosarr.db.models import (
    AuditLog,
    DiscordLink,
    DiscordRole,
    Library,
    ManualGrant,
    PendingRemoval,
    PlexUser,
    RoleLibrary,
)
from woosarr.dev.demo import ALICE, SERIES_FANS
from woosarr.plex_gateway import PlexUser as GwUser
from woosarr.services import cleanup


class FailingWrites:
    """Wraps the fake gateway; writes fail until .ok is set."""

    def __init__(self, gw):
        self.gw, self.ok = gw, False

    def __getattr__(self, name):
        return getattr(self.gw, name)

    def set_user_libraries(self, uid, libs):
        if not self.ok:
            raise RuntimeError("plex.tv said no")
        return self.gw.set_user_libraries(uid, libs)


class RemoveAccessTests(Base):
    def setUp(self):
        super().setUp()
        # 12 = an unlinked friend with libraries shared directly in Plex ("external").
        self.gw.users.append(GwUser("12", "friendly_fred", "m@x.com"))
        self.gw.shares["12"] = {"1", "2", "3"}
        with self.db.session() as s:
            s.add(PlexUser(plex_user_id="12", username="friendly_fred"))
        self.sync.run_now(None, "cache shares")  # the answer is worked out from the share cache

    def pending(self):
        with self.db.session() as s:
            return sorted((r.plex_user_id, r.library_id) for r in s.scalars(select(PendingRemoval)))

    def test_answers_at_once_and_the_sync_removes(self):
        writes = len(self.gw.writes)
        [r] = self.sync.request_removal(["12"], ["1", "2"], "admin:test")
        self.assertEqual((r["removed"], r["kept_by_roles"], r["error"]), (["1", "2"], [], None))
        self.assertEqual(len(self.gw.writes), writes)  # nothing written yet: no Plex call, no wait
        self.assertEqual(self.pending(), [("12", "1"), ("12", "2")])
        self.assertIn("12", self.sync._pending_users)  # a sync is queued for the user
        self.sync.run_now(["12"], "queued")
        self.assertEqual(self.gw.shares["12"], {"3"})
        self.assertEqual(self.gw.writes[-1], ("12", frozenset({"3"})))  # complete set written
        self.assertEqual(self.pending(), [])
        with self.db.session() as s:
            entry = s.scalar(select(AuditLog).where(AuditLog.action == "access_changed",
                                                    AuditLog.target_id == "12"))
            self.assertEqual(entry.details["reasons"], {"1": "removed by an admin", "2": "removed by an admin"})

    def test_linked_user_keeps_role_granted_libraries(self):
        with self.db.session() as s:
            s.add(ManualGrant(plex_user_id="11", library_id="3", granted_by="admin:x"))
        [r] = self.sync.request_removal(["11"], ["1", "3"], "admin:test")
        # alice's roles grant 1 (movies) and 2 (tv); 3 is exempt + manual -> removable
        self.assertEqual((r["removed"], r["kept_by_roles"], r["manual_removed"]), (["3"], ["1"], ["3"]))
        self.sync.run_now(["11"], "queued")
        self.assertEqual(self.gw.shares["11"], {"1", "2"})
        self.assertEqual(self.pending(), [])  # the kept one is dropped too
        with self.db.session() as s:
            self.assertEqual(s.scalars(select(ManualGrant)).all(), [])

    def test_last_library_removal_and_not_shared(self):
        self.gw.shares["12"] = {"1", "2"}
        self.sync.run_now(None, "cache shares")
        [r] = self.sync.request_removal(["12"], ["1", "2", "3"], "admin:test")
        self.assertEqual(r["not_shared"], ["3"])
        self.assertEqual(self.pending(), [("12", "1"), ("12", "2")])  # nothing to do for 3
        self.sync.run_now(["12"], "queued")
        self.assertEqual(self.gw.shares["12"], set())
        self.assertEqual(self.pending(), [])

    def test_dry_run_keeps_it_pending(self):
        with self.db.session() as s:
            app_settings.update(s, {"dry_run": True})
        [r] = self.sync.request_removal(["12"], ["1"], "admin:test")
        self.assertEqual(r["removed"], ["1"])
        self.sync.run_now(["12"], "queued")
        self.assertEqual(self.gw.shares["12"], {"1", "2", "3"})
        self.assertEqual(self.pending(), [("12", "1")])
        with self.db.session() as s:
            self.assertTrue(s.scalar(select(AuditLog).where(AuditLog.action == "access_removal_requested")).dry_run)
            planned = s.scalar(select(AuditLog).where(AuditLog.action == "access_planned", AuditLog.target_id == "12"))
            self.assertEqual(planned.details["remove"], ["1"])
            app_settings.update(s, {"dry_run": False})
        self.sync.run_now(["12"], "live")  # going live carries it out
        self.assertEqual(self.gw.shares["12"], {"2", "3"})
        self.assertEqual(self.pending(), [])

    def test_nothing_to_do_says_why_in_the_log(self):
        """With names, not ids (owner 2026-12-07: "Name the role(s) in the log. Not the role number")."""
        with self.db.session() as s:
            s.add_all([DiscordRole(role_id="movies", name="Movie Night"), DiscordRole(role_id="tv", name="Series Fans")])
            s.add(RoleLibrary(role_id="tv", library_id="1"))  # Movies from two of alice's roles
        self.gw.shares["11"] = {"1", "2"}
        self.sync.run_now(None, "cache shares")
        with self.assertLogs("woosarr.sync", "INFO") as logs:
            [r] = self.sync.request_removal(["11"], ["1", "2", "3"], "admin:test")
        self.assertEqual((r["kept_by_roles"], r["not_shared"]), (["1", "2"], ["3"]))
        self.assertEqual(self.pending(), [])
        line = next(m for m in logs.output if "nothing to do" in m)
        self.assertIn("nothing to do for alice: Movies stays because their Discord roles Movie Night and Series Fans "
                      "grant it; TV stays because their Discord role Series Fans grants it (take the role away in "
                      "Discord, or change the role mapping on the Roles page); Kids isn't shared with them", line)
        self.assertFalse(any("removal queued" in m for m in logs.output))

    def test_queued_line_names_libraries_and_users(self):
        with self.assertLogs("woosarr.sync", "INFO") as logs:
            self.sync.request_removal(["12"], ["1", "2"], "admin:test")
        self.assertIn("removal queued by admin:test: Movies and TV from 1 user (friendly_fred)",
                      next(m for m in logs.output if "removal queued" in m))

    def test_owner_refused(self):
        with self.db.session() as s:
            s.get(PlexUser, "12").is_owner = True
        [r] = self.sync.request_removal(["12"], ["1"], "admin:test")
        self.assertIn("owner", r["error"])
        self.assertEqual(self.pending(), [])

    def test_next_sync_does_not_bring_it_back_for_unlinked(self):
        self.sync.request_removal(["12"], ["1"], "admin:test")
        self.sync.run_now(None, "full")
        self.sync.run_now(None, "after")
        self.assertNotIn("1", self.gw.shares["12"])
        with self.db.session() as s:
            self.assertIsNone(s.scalar(select(DiscordLink).where(DiscordLink.plex_user_id == "12")))

    def test_cancel_before_the_sync(self):
        with self.db.session() as s:
            s.add(ManualGrant(plex_user_id="12", library_id="2", granted_by="admin:x"))
        self.sync.request_removal(["12"], ["1", "2"], "admin:test")
        self.assertEqual(self.sync.cancel_removal(["12"], ["2"], "admin:test"), 1)
        self.sync.run_now(["12"], "queued")
        self.assertEqual(self.gw.shares["12"], {"2", "3"})
        with self.db.session() as s:
            self.assertIsNotNone(s.get(ManualGrant, ("12", "2")))  # the grant only goes when the removal is done
            actions = s.scalars(select(AuditLog.action)).all()
        self.assertIn("access_removal_cancelled", actions)

    def test_failed_write_is_kept_with_the_reason_and_retried(self):
        failing = FailingWrites(self.gw)
        self.sync._gateway = lambda: failing
        self.sync.request_removal(["12"], ["1"], "admin:test")
        report = self.sync.run_now(["12"], "queued")
        self.assertEqual(report.errors, 1)
        with self.db.session() as s:
            row = s.get(PendingRemoval, ("12", "1"))
            self.assertIn("plex.tv said no", row.last_error)
        failing.ok = True
        self.sync.run_now(["12"], "retry")
        self.assertEqual(self.gw.shares["12"], {"2", "3"})
        self.assertEqual(self.pending(), [])

    def test_already_gone_in_plex_is_just_cleared(self):
        self.sync.request_removal(["12"], ["1"], "admin:test")
        self.gw.shares["12"] = {"2", "3"}  # someone removed it in Plex meanwhile
        writes = len(self.gw.writes)
        self.sync.run_now(None, "full")
        self.assertEqual(len(self.gw.writes), writes)
        self.assertEqual(self.pending(), [])

    def test_leave_policy_keep_all_still_removes(self):
        # alice left the Discord server; keep_all leaves her account alone, but not the admin's removal.
        with self.db.session() as s:
            app_settings.update(s, {"leave_policy": "keep_all"})
            from woosarr.db.models import DiscordMember
            s.get(DiscordMember, "d1").in_guild = False
        self.sync.request_removal(["11"], ["1"], "admin:test")
        self.sync.run_now(["11"], "queued")
        self.assertEqual(self.gw.shares["11"], {"2", "3"})

    def test_forgotten_library_drops_its_pending_removal(self):
        self.sync.request_removal(["12"], ["3"], "admin:test")
        with self.db.session() as s:
            s.get(Library, "3").removed = True
            cleanup.forget_removed_libraries(s)
        self.assertEqual(self.pending(), [])


class RemoveAccessApiTests(unittest.TestCase):
    def test_endpoints(self):
        h = AppHarness(demo=True)
        try:
            c = h.setup_admin()
            sync = h.app.state.sync
            sync.run_now(None, "load")
            c.patch("/api/v1/settings", json={"dry_run": False})
            r = c.post("/api/v1/users/remove-access", json={"plex_user_ids": ["1002"], "library_ids": ["6"]})
            self.assertEqual(r.status_code, 200, r.text)
            body = r.json()[0]
            self.assertEqual((body["username"], body["removed"], body["dry_run"]), ("bob", ["6"], False))
            [lib] = [x for x in c.get("/api/v1/users/1002").json()["libraries"] if x["library_id"] == "6"]
            self.assertEqual((lib["shared"], lib["pending_removal"], lib["removal_error"]), (True, True, None))
            sync.run_now(["1002"], "queued")
            libs = [x["library_id"] for x in c.get("/api/v1/users/1002").json()["libraries"]]
            self.assertNotIn("6", libs)
            self.assertEqual(c.post("/api/v1/users/remove-access",
                                    json={"plex_user_ids": ["nope"], "library_ids": ["6"]}).status_code, 404)
            self.assertEqual(c.post("/api/v1/users/remove-access",
                                    json={"plex_user_ids": ["1002"], "library_ids": ["nope"]}).status_code, 404)
        finally:
            h.close()

    def test_cancel_and_add_back(self):
        h = AppHarness(demo=True)
        try:
            c = h.setup_admin()
            sync = h.app.state.sync
            sync.run_now(None, "load")
            c.patch("/api/v1/settings", json={"dry_run": False})
            c.post("/api/v1/users/remove-access", json={"plex_user_ids": ["1002"], "library_ids": ["6"]})
            r = c.post("/api/v1/users/pending-removals/cancel", json={"plex_user_ids": ["1002"], "library_ids": ["6"]})
            self.assertEqual(r.json(), {"cancelled": 1})
            c.post("/api/v1/users/remove-access", json={"plex_user_ids": ["1002"], "library_ids": ["6"]})
            # Adding the library back (manual grant) cancels the removal as well.
            c.post("/api/v1/users/manual-grants", json={"plex_user_ids": ["1002"], "library_ids": ["6"], "action": "add"})
            sync.run_now(["1002"], "queued")
            [lib] = [x for x in c.get("/api/v1/users/1002").json()["libraries"] if x["library_id"] == "6"]
            self.assertEqual((lib["shared"], lib["pending_removal"]), (True, False))
        finally:
            h.close()


class PreviewAndUndoTests(Base):
    def setUp(self):
        super().setUp()
        self.gw.users.append(GwUser("12", "friendly_fred", "m@x.com"))
        self.gw.shares["12"] = {"1", "2", "3"}
        with self.db.session() as s:
            s.add(PlexUser(plex_user_id="12", username="friendly_fred"))
        self.sync.run_now(None, "cache shares")  # the preview reads the share cache

    def test_preview_matches_the_real_removal(self):
        from woosarr.services import impact

        with self.db.session() as s:
            preview = {p["plex_user_id"]: p for p in impact.removal_preview(s, ["11", "12"], ["1", "3"])}
        results = {r["plex_user_id"]: r for r in self.sync.request_removal(["11", "12"], ["1", "3"], "admin:t")}
        self.sync.run_now(["11", "12"], "queued")
        for uid in ("11", "12"):
            self.assertEqual(preview[uid]["removed"], results[uid]["removed"], uid)
            self.assertEqual(preview[uid]["kept_by_roles"], results[uid]["kept_by_roles"], uid)
        self.assertEqual(self.gw.shares["11"], {"1", "2"})
        self.assertEqual(self.gw.shares["12"], {"2"})

    def test_restore_still_gives_libraries_back(self):
        """/users/restore-access (kept for scripts) after a removal was carried out."""
        with self.db.session() as s:
            s.add(ManualGrant(plex_user_id="12", library_id="2", granted_by="admin:x"))
        [r] = self.sync.request_removal(["12"], ["1", "2"], "admin:t")
        self.sync.run_now(["12"], "queued")
        self.assertEqual(self.gw.shares["12"], {"3"})
        [u] = self.sync.restore_access([{"plex_user_id": "12", "library_ids": r["removed"],
                                         "manual_library_ids": r["manual_removed"]}], "admin:t")
        self.assertEqual(u["restored"], ["1", "2"])
        self.assertEqual(self.gw.shares["12"], {"1", "2", "3"})
        with self.db.session() as s:
            self.assertIsNotNone(s.get(ManualGrant, ("12", "2")))
            actions = s.scalars(select(AuditLog.action)).all()
        self.assertIn("access_restored_admin", actions)


class SettingsImpactTests(Base):
    def test_going_live_and_policies(self):
        from woosarr.core.app_settings import AppSettings
        from woosarr.services import impact

        with self.db.session() as s:
            app_settings.update(s, {"dry_run": True})
        self.gw.shares["11"] = {"1"}  # alice is missing TV (2) that her roles grant
        self.sync.run_now(None, "cache")
        with self.db.session() as s:
            live = impact.settings_impact(s, AppSettings.model_validate(
                app_settings.load(s).model_dump() | {"dry_run": False}))
        self.assertEqual(live, [{"plex_user_id": "11", "username": "alice", "gain": ["2"], "lose": []}])
        with self.db.session() as s:
            app_settings.update(s, {"dry_run": False})
            link = s.scalar(select(DiscordLink).where(DiscordLink.plex_user_id == "11"))
            link.verified = False
        self.gw.shares["11"] = {"1", "2"}
        self.sync.run_now(None, "cache")
        with self.db.session() as s:
            ignore = impact.settings_impact(s, AppSettings.model_validate(
                app_settings.load(s).model_dump() | {"ignore_unverified_links": True}))
        self.assertEqual(ignore, [])  # unmanaged users keep what they have: no loss

    def test_endpoints(self):
        h = AppHarness(demo=True)
        try:
            c = h.setup_admin()
            h.app.state.sync.run_now(None, "load")
            c.put("/api/v1/users/1001/link", json={"discord_user_id": ALICE})
            c.put(f"/api/v1/roles/{SERIES_FANS}/libraries", json={"library_ids": ["2", "3"]})
            r = c.post("/api/v1/settings/preview", json={"dry_run": False}).json()
            self.assertEqual(r["users_gaining"], 1)
            self.assertEqual(r["users"][0]["gain"], ["3"])  # alice has TV, lacks Anime
            self.assertEqual(c.post("/api/v1/settings/preview", json={"bogus": 1}).status_code, 422)
            p = c.post("/api/v1/users/remove-access/preview",
                       json={"plex_user_ids": ["1001", "1002"], "library_ids": ["2", "6"]}).json()
            by = {x["plex_user_id"]: x for x in p}
            self.assertEqual(by["1001"]["kept_by_roles"], ["2"])
            self.assertEqual(by["1002"]["removed"], ["6"])
            c.patch("/api/v1/settings", json={"dry_run": False})
            done = c.post("/api/v1/users/remove-access", json={"plex_user_ids": ["1002"], "library_ids": ["6"]}).json()
            h.app.state.sync.run_now(["1002"], "queued")
            undo = c.post("/api/v1/users/restore-access", json={"items": [
                {"plex_user_id": "1002", "library_ids": done[0]["removed"]}]}).json()
            self.assertEqual(undo[0]["restored"], ["6"])
        finally:
            h.close()
