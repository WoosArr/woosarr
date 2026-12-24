"""4K requests through Seerr (P13-11): the 4K roles, Seerr's 4K servers, submitting with is4k,
4K status tracking, the "Request in 4K" button and the admin API."""

import asyncio
import logging
import unittest
from types import SimpleNamespace
from unittest import mock

import discord
from sqlalchemy import select

from tests.fake_seerr import KEY, FakeSeerr
from tests.helpers import AppHarness
from tests.test_requests import GUILD, URL, Base, FakeChannel, FakeInteraction
from woosarr.db.models import AuditLog, DiscordMember, MediaRequest
from woosarr.services import discord_requests, media_requests
from woosarr.services.discord_bot import DiscordService
from woosarr.services.seerr import request_state

UHD = "910"  # the 4K role


class FourKBase(Base):
    def setUp(self):
        super().setUp()
        self.connect()
        self.seerr.add_user(plex_id=13, email="carol@x", plex_username="carol")
        with self.db.session() as s:
            s.get(DiscordMember, "501").role_ids = ["900", UHD]  # alice has the 4K role, carol doesn't
        self.settings(request_4k=True, request_4k_movie_role_ids=[UHD], request_4k_tv_role_ids=[UHD])

    def run_async(self, coro):
        return asyncio.run(coro)

    def rows(self):
        with self.db.session() as s:
            return [(r.title, r.is4k, r.status) for r in s.scalars(select(MediaRequest).order_by(MediaRequest.id))]


class ClientTests(FourKBase):
    def test_details_carry_the_4k_status_of_titles_and_seasons(self):
        self.seerr.media[("movie", 27205)] = {"status": 5, "status4k": 1}
        movie = self.svc.details("movie", 27205)
        self.assertEqual((movie.status, movie.status4k), ("available", "unknown"))
        self.seerr.media[("tv", 1396)] = {"status": 4, "status4k": 2, "seasons": {1: 5, 2: 5}, "seasons4k": {1: 2}}
        show = self.svc.details("tv", 1396)
        self.assertEqual([(s.number, s.status, s.status4k) for s in show.seasons][:3],
                         [(1, "available", "pending"), (2, "available", "unknown"), (3, "unknown", "unknown")])
        self.assertEqual(discord_requests.requestable_seasons(show), [3, 4, 5])
        self.assertEqual(discord_requests.requestable_seasons(show, True), [2, 3, 4, 5])

    def test_request_state_reads_the_4k_status_for_4k_requests(self):
        req = {"status": 2, "is4k": True, "media": {"status": 5, "status4k": 3}}
        self.assertEqual(request_state(req), "approved")
        self.assertEqual(request_state(dict(req, is4k=False)), "available")
        self.assertEqual(request_state(dict(req, media={"status": 1, "status4k": 5})), "available")

    def test_seerrs_4k_servers(self):
        self.assertEqual(self.svc.four_k_servers(), {"movie": True, "tv": True})
        self.seerr.four_k["tv"] = False
        self.assertEqual(self.svc.four_k_servers(), {"movie": True, "tv": True})  # cached for 10 minutes
        self.svc._forget()
        self.assertEqual(self.svc.four_k_servers(), {"movie": True, "tv": False})
        status = self.svc.status()
        self.assertEqual((status["movie_4k"], status["tv_4k"]), (True, False))
        self.assertEqual((self.svc.test(URL, KEY)["movie_4k"], self.svc.test(URL, KEY)["tv_4k"]), (True, False))
        self.svc._forget()
        self.seerr.down = True
        with self.assertLogs("woosarr.requests", logging.WARNING) as logs:
            self.assertEqual(self.svc.four_k_servers(), {})  # not answering: no 4K offered for now
        self.assertIn("4K requests not offered for now", logs.output[0])


class WhoMayTests(FourKBase):
    def may(self, uid, admin=False, media_type="movie"):
        with self.db.session() as s:
            return self.svc.may_request_4k(s, uid, admin, media_type)

    def test_4k_roles_and_admins(self):
        self.assertTrue(self.may("501"))
        self.assertFalse(self.may("503"))  # no 4K role
        self.assertTrue(self.may("503", admin=True))  # Discord admins may
        self.assertFalse(self.may("999"))  # not a member
        with self.db.session() as s:
            s.get(DiscordMember, "501").in_guild = False
        self.assertFalse(self.may("501"))  # left the server

    def test_off_by_default_and_when_turned_off(self):
        self.settings(request_4k=False)
        self.assertFalse(self.may("501"))
        self.assertFalse(self.may("501", admin=True))
        self.settings(request_4k=True, request_4k_movie_role_ids=[], request_4k_tv_role_ids=[])
        self.assertFalse(self.may("501"))  # on with no roles: admins only
        self.assertTrue(self.may("501", admin=True))

    def test_movies_and_shows_have_their_own_roles(self):
        movies, shows = "920", "930"
        with self.db.session() as s:
            s.get(DiscordMember, "501").role_ids = [movies]
            s.get(DiscordMember, "503").role_ids = [shows]
        self.settings(request_4k_movie_role_ids=[movies], request_4k_tv_role_ids=[shows])
        self.assertEqual((self.may("501", media_type="movie"), self.may("501", media_type="tv")), (True, False))
        self.assertEqual((self.may("503", media_type="movie"), self.may("503", media_type="tv")), (False, True))
        self.assertEqual((self.svc.offers_4k("501", False, "movie"), self.svc.offers_4k("501", False, "tv")),
                         (True, False))
        shows_only = self.svc.submit("501", False, "tv", 1396, four_k=True)
        self.assertEqual(shows_only.message, "Your Discord roles don't allow 4K show requests.")
        self.assertTrue(self.svc.submit("503", False, "tv", 1396, four_k=True).ok)

    def test_the_single_role_list_of_the_first_build_becomes_both_lists(self):
        from woosarr.core import app_settings
        from woosarr.db.models import Setting
        with self.db.session() as s:  # stored by the first 4K build (one list for both types)
            doc = {k: v for k, v in app_settings.load(s).model_dump().items()
                   if k not in ("request_4k_movie_role_ids", "request_4k_tv_role_ids")}
            s.get(Setting, app_settings.KEY).value = doc | {"request_4k_role_ids": [UHD, "940"]}
        with self.db.session() as s:
            st = app_settings.load(s)
        self.assertEqual((st.request_4k_movie_role_ids, st.request_4k_tv_role_ids), ([UHD, "940"], [UHD, "940"]))
        self.assertNotIn("request_4k_role_ids", st.model_dump())
        self.assertTrue(self.may("501", media_type="tv"))

    def test_offered_only_for_types_seerr_has_a_4k_server_for(self):
        self.assertTrue(self.svc.offers_4k("501", False, "movie"))
        self.assertFalse(self.svc.offers_4k("503", False, "movie"))
        self.seerr.four_k["tv"] = False
        self.svc._forget()
        self.assertTrue(self.svc.offers_4k("501", False, "movie"))
        self.assertFalse(self.svc.offers_4k("501", False, "tv"))


class SubmitTests(FourKBase):
    def test_4k_request_goes_to_seerr_with_is4k(self):
        r = self.svc.submit("501", False, "movie", 27205, four_k=True)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(r.message, "Requested **Inception** (2010) in 4K: waiting for approval.")
        post = next(c for c in self.seerr.calls if c[0] == "POST" and c[1] == "/request")
        self.assertEqual(post[2]["json"], {"mediaType": "movie", "mediaId": 27205, "is4k": True})
        self.assertEqual(self.rows(), [("Inception", True, "pending")])
        with self.db.session() as s:
            entry = s.scalar(select(AuditLog).where(AuditLog.action == "request_created"))
            self.assertTrue(entry.details["is4k"])
            self.assertEqual([r["is4k"] for r in media_requests.recent(s)], [True])

    def test_regular_and_4k_copies_are_separate_requests(self):
        self.assertTrue(self.svc.submit("501", False, "movie", 27205).ok)
        self.assertTrue(self.svc.submit("501", False, "movie", 27205, four_k=True).ok)
        dup = self.svc.submit("501", False, "movie", 27205, four_k=True)
        self.assertEqual((dup.ok, dup.message), (False, "**Inception** is already requested in 4K."))
        self.assertEqual(self.rows(), [("Inception", False, "pending"), ("Inception", True, "pending")])
        self.assertTrue(self.svc.submit("501", False, "tv", 1396, four_k=True).ok)
        again = self.svc.submit("501", False, "tv", 1396, four_k=True)
        self.assertEqual(again.message, "Every season of **Breaking Bad** is already requested or available in 4K.")

    def test_refused_without_the_4k_role_or_seerrs_4k_server_or_permission(self):
        denied = self.svc.submit("503", False, "movie", 27205, four_k=True)
        self.assertEqual((denied.ok, denied.message), (False, "Your Discord roles don't allow 4K movie requests."))
        with self.db.session() as s:
            entry = s.scalar(select(AuditLog).where(AuditLog.action == "request_denied"))
            self.assertEqual((entry.target_id, entry.details["is4k"]), ("503", True))
        self.seerr.four_k["movie"] = False
        self.svc._forget()
        with self.assertLogs("woosarr.requests", logging.WARNING) as logs:
            none = self.svc.submit("501", False, "movie", 27205, four_k=True)
        self.assertEqual(none.message, "Seerr has no 4K server for movies.")
        self.assertIn("Seerr has no 4K server for movies", logs.output[-1])
        with mock.patch.object(self.svc, "four_k_servers", return_value={}):  # Seerr didn't answer that check
            self.assertIn("Seerr isn't answering", self.svc.submit("501", False, "movie", 27205, four_k=True).message)
        self.seerr.four_k["movie"] = True
        self.svc._forget()
        self.seerr.users[self.alice_seerr]["can_request_4k"] = False  # Seerr's own 4K permission
        refused = self.svc.submit("501", False, "movie", 27205, four_k=True)
        self.assertEqual(refused.message, "Seerr refused: You do not have permission to make 4K movie requests.")
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.svc.submit("501", False, "movie", 27205).ok)  # the regular copy still works


class PollTests(FourKBase):
    def test_4k_requests_follow_the_4k_status_and_say_4k(self):
        self.svc.submit("501", False, "movie", 27205, four_k=True)
        rid = max(self.seerr.requests)
        self.seerr.requests[rid]["media"]["status"] = 5  # the regular copy is on Plex: not this request
        self.assertEqual(self.svc.poll(), [])
        self.seerr.set_request_status(rid, status=2, media_status=3)
        notes = self.svc.poll()
        self.assertEqual([n.text for n in notes], ["Your 4K request for **Inception** (2010) is approved, on its way."])
        self.seerr.set_request_status(rid, media_status=5)
        self.assertEqual(self.svc.poll()[0].text, "Your 4K request for **Inception** (2010) is available on Plex.")
        self.assertEqual(self.rows(), [("Inception", True, "available")])

    def test_retry_reads_the_4k_status(self):
        self.svc.submit("501", False, "movie", 27205, four_k=True)
        rid = max(self.seerr.requests)
        self.seerr.requests[rid]["media"]["status"] = 5
        self.seerr.set_request_status(rid, status=4)
        self.svc.poll()
        with self.db.session() as s:
            row_id = s.scalars(select(MediaRequest)).one().id
        self.assertEqual(self.svc.retry(row_id, "admin:test"), "approved")  # not "available" from the regular copy


class DiscordTests(FourKBase):
    def setUp(self):
        super().setUp()
        self.discord = DiscordService(self.db, self.secrets, lambda *a, **k: None, plex=None, requests=self.svc)

    def card(self, uid, title="movie:27205"):
        it = FakeInteraction(user_id=uid)
        self.run_async(self.discord.handle_request_command(it, title))
        _kind, content, kw = it.log[-1]
        return dict(kw, content=content)

    def test_4k_button_and_status_only_for_members_with_the_4k_role(self):
        kw = self.card(501)
        view = kw["view"]
        self.assertEqual([b.label for b in view.children if isinstance(b, discord.ui.Button) and not b.url],
                         ["Request", "Request in 4K", "Cancel"])
        self.assertEqual(next(f.value for f in kw["embed"].fields if f.name == "4K"), "Not in 4K yet")
        plain = self.card(503)
        self.assertIsNone(plain["view"].button_4k)
        self.assertEqual([b.label for b in plain["view"].children if isinstance(b, discord.ui.Button) and not b.url],
                         ["Request", "Cancel"])
        self.assertNotIn("4K", [f.name for f in plain["embed"].fields])
        self.seerr.four_k["movie"] = False
        self.svc._forget()
        self.assertIsNone(self.card(501)["view"].button_4k)  # Seerr has no 4K Radarr

    def test_pressing_request_in_4k(self):
        self.seerr.media[("movie", 27205)] = {"status": 5, "status4k": 1}
        kw = self.card(501)
        view = kw["view"]
        self.assertTrue(view.button.disabled)  # on Plex already
        self.assertFalse(view.button_4k.disabled)
        self.assertIsNone(kw.get("content") or None)  # something is left to request: the 4K copy
        press = FakeInteraction()
        self.run_async(view._request_4k(press))
        self.assertEqual(press.log[-1][1]["content"], "Requested **Inception** (2010) in 4K: waiting for approval.")
        self.assertEqual(self.rows(), [("Inception", True, "pending")])
        self.seerr.media[("movie", 27205)]["status4k"] = 5
        self.assertEqual(self.card(501)["content"], "Nothing left to request for this title.")

    def test_season_menu_lists_seasons_missing_in_either_quality(self):
        self.seerr.media[("tv", 1396)] = {"status": 4, "status4k": 1, "seasons": {1: 5, 2: 5, 3: 5, 4: 5}}
        item = self.svc.details("tv", 1396)
        view = discord_requests.RequestView(self.discord, 501, item, four_k=True)
        self.assertEqual([o.value for o in view.season_select.options], ["1", "2", "3", "4", "5"])
        self.assertEqual(view.season_select.options[0].description, "10 episodes · only missing in 4K")
        self.assertEqual(view.season_select.options[4].description, "10 episodes")
        self.assertEqual((view.button.label, view.button_4k.label),
                         ("Request all missing seasons", "Request all missing seasons in 4K"))
        view.season_select._values = ["1", "2"]  # picked: missing only in 4K
        self.run_async(view._seasons(FakeInteraction(component=True)))
        self.assertEqual((view.button.label, view.button.disabled), ("Request 0 seasons", True))
        self.assertEqual((view.button_4k.label, view.button_4k.disabled), ("Request 2 seasons in 4K", False))
        view.season_select._values = ["1", "5"]
        self.run_async(view._seasons(FakeInteraction(component=True)))
        self.assertEqual(view.button.label, "Request 1 season")
        press = FakeInteraction()
        self.run_async(view._request(press))  # the regular button sends only the season missing in that quality
        body = [c for c in self.seerr.calls if c[1] == "/request"][-1][2]["json"]
        self.assertEqual((body["seasons"], body["is4k"]), ([5], False))
        plain = discord_requests.RequestView(self.discord, 503, item)
        self.assertEqual([o.value for o in plain.season_select.options] if hasattr(plain, "season_select") else [],
                         [])  # without 4K only season 5 is missing: no menu
        self.assertEqual(plain.button.label, "Request all missing seasons")

    def test_public_post_says_4k(self):
        patcher = mock.patch("discord.TextChannel", FakeChannel)
        patcher.start()
        self.addCleanup(patcher.stop)
        channel = FakeChannel()
        guild = SimpleNamespace(me=object(), get_channel=lambda cid: channel if cid == channel.id else None)
        self.discord._client = SimpleNamespace(is_ready=lambda: True, guild_id=GUILD, get_guild=lambda _g: guild)
        self.settings(request_visibility="public", request_channel_id=str(channel.id))
        view = discord_requests.RequestView(self.discord, 501, self.svc.details("movie", 27205), four_k=True)
        self.run_async(view._request_4k(FakeInteraction()))
        self.assertEqual(channel.sent[0]["content"], "<@501> requested **Inception** (2010) in 4K")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.h = AppHarness()
        self.c = self.h.setup_admin()
        self.seerr = FakeSeerr()
        self.h.app.state.requests._session_factory = self.seerr.session

    def tearDown(self):
        self.h.close()

    def test_seerr_4k_servers_and_settings(self):
        self.assertIsNone(self.c.get("/api/v1/requests/seerr").json()["movie_4k"])  # not connected
        self.seerr.four_k["tv"] = False
        tested = self.c.post("/api/v1/requests/seerr/test", json={"url": URL, "api_key": KEY}).json()
        self.assertEqual((tested["movie_4k"], tested["tv_4k"]), (True, False))
        st = self.c.put("/api/v1/requests/seerr", json={"url": URL, "api_key": KEY}).json()
        self.assertEqual((st["movie_4k"], st["tv_4k"]), (True, False))
        settings = self.c.get("/api/v1/settings").json()
        self.assertEqual((settings["request_4k"], settings["request_4k_movie_role_ids"],
                          settings["request_4k_tv_role_ids"]), (False, [], []))  # off by default
        r = self.c.patch("/api/v1/settings", json={"request_4k": True, "request_4k_movie_role_ids": [UHD]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["request_4k"], r.json()["request_4k_movie_role_ids"],
                          r.json()["request_4k_tv_role_ids"]), (True, [UHD], []))
        self.assertEqual(self.c.get("/api/v1/requests").json(), [])
