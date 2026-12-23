"""The request slash command (default `/request`, name set in Settings) (plan P13-01).

Flow (all replies private): search-as-you-type over Seerr -> pick a title
(or choose from a menu when the text wasn't picked from the suggestions) ->
details with poster and status -> seasons for shows -> Request. The request
is made as the member's own Seerr user (services/media_requests.py). Members
allowed 4K requests (P13-11) also get "Request in 4K" when Seerr has a 4K
server for that type; the card then shows the 4K status too.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands

from woosarr.core import app_settings
from woosarr.core import names as log_names
from woosarr.services import audit, media_links
from woosarr.services.discord_text import link_text, safe
from woosarr.services.discord_timing import acknowledge
from woosarr.services.media_requests import STATE_TEXT, Notice, RequestDenied, RequestService
from woosarr.services.seerr import Details, Hit, SeerrError, split_year, title_words
from woosarr.services.tvdb_pages import TvdbPages

if TYPE_CHECKING:
    from woosarr.services.discord_bot import DiscordService

log = logging.getLogger("woosarr.discord.requests")

AUTOCOMPLETE_SECONDS = 2.5  # Discord drops autocomplete answers after 3 s
# Discord asks for suggestions on every keystroke and discards the older asks as the member types
# on: wait this long and search only if nothing newer came from the same member.
SUGGEST_SETTLE_SECONDS = 0.35
PICK = re.compile(r"^(movie|tv):(\d{1,10})$")
TVDB_SECONDS = 1.2  # reading a TVDB page while suggesting (it usually takes 0.5-1 s); else search by name
LINK_HELP = "help:links"  # value of the suggestion that explains which links work
REQUESTABLE = ("unknown", "deleted")
STATUS_LINE = {
    "unknown": "Not on Plex yet",
    "deleted": "Not on Plex yet",
    "pending": "Already requested, waiting for approval",
    "processing": "Already requested, on its way",
    "partially_available": "Partly available on Plex",
    "available": "Available on Plex",
    "blocklisted": "Can't be requested (blocklisted)",
}
COLOR = 0x8B5CF6


def is_admin(user: Any, admin_role_ids: list[str]) -> bool:
    """Whether a member counts as a WooSarr admin in Discord commands (setting admin_role_ids).
    The server owner always does. No admin roles chosen: roles granting Manage Server or
    Administrator. Admin roles chosen: only those roles."""
    guild = getattr(user, "guild", None)
    if guild is not None and getattr(guild, "owner_id", None) == getattr(user, "id", None):
        return True
    if admin_role_ids:
        return bool(set(admin_role_ids) & {str(r.id) for r in getattr(user, "roles", None) or ()})
    perms = getattr(user, "guild_permissions", None)
    return bool(perms and (perms.manage_guild or perms.administrator))


def embed(item: Details, four_k: bool = False) -> discord.Embed:
    """The title's card. four_k: also show its 4K status (members who may request 4K)."""
    kind = "Movie" if item.media_type == "movie" else "TV show"
    title = f"{item.title} ({item.year})" if item.year else item.title
    overview = safe(item.overview, 400)  # TMDB text: description renders markdown links
    e = discord.Embed(title=title[:256], url=item.tmdb_url, description=overview or None, color=COLOR)
    e.add_field(name="Type", value=kind)
    e.add_field(name="Status", value=STATUS_LINE.get(item.status, item.status))
    if four_k:
        e.add_field(name="4K", value=STATUS_LINE.get(item.status4k, item.status4k).replace("on Plex", "in 4K"))
    if item.seasons:
        missing = f"{len(requestable_seasons(item))} not on Plex yet"
        if four_k:
            missing += f", {len(requestable_seasons(item, True))} not in 4K yet"
        e.add_field(name="Seasons", value=f"{len(item.seasons)} ({missing})")
    if item.poster:
        e.set_thumbnail(url=item.poster)
    return e


def link_view(item: Details) -> discord.ui.View:
    """Only link buttons: safe to leave on a public post (nothing reaches the bot)."""
    view = discord.ui.View(timeout=None)
    for label, url in item.links():
        view.add_item(discord.ui.Button(label=label, url=url, style=discord.ButtonStyle.link))
    return view


def status_text(state: str) -> str:
    text = STATE_TEXT.get(state, state)
    return text[:1].upper() + text[1:]


def set_status(e: discord.Embed, state: str) -> discord.Embed:
    for i, f in enumerate(e.fields):
        if f.name == "Status":
            e.set_field_at(i, name="Status", value=status_text(state), inline=f.inline)
            return e
    return e.add_field(name="Status", value=status_text(state))


def requestable_seasons(item: Details, four_k: bool = False) -> list[int]:
    return [s.number for s in item.seasons if s.state(four_k) in REQUESTABLE]


def can_request(item: Details, four_k: bool = False) -> bool:
    """Something is left to request (of the 4K copy, with four_k). A blocklisted title can't be
    requested in either quality (Seerr keeps the blocklist in the regular status)."""
    if item.status == "blocklisted":
        return False
    if item.media_type == "tv":
        return bool(requestable_seasons(item, four_k))
    return (item.status4k if four_k else item.status) in REQUESTABLE


class _Owned(discord.ui.View):
    def __init__(self, owner_id: int, timeout: float = 600) -> None:
        super().__init__(timeout=timeout)
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This isn't your request.", ephemeral=True)
            return False
        return True


class PickView(_Owned):
    """A menu of search results, for text that wasn't picked from the suggestions."""

    def __init__(self, service: DiscordService, owner_id: int, hits: list[Hit]) -> None:
        super().__init__(owner_id)
        self.service = service
        select = discord.ui.Select(placeholder="Choose a movie or show", min_values=1, max_values=1, options=[
            discord.SelectOption(label=f"{n}. {h.label(100 - len(f'{n}. '))}", value=h.key,
                                 description=(h.overview[:97] + "…") if len(h.overview) > 100 else (h.overview or None))
            for n, h in enumerate(hits[:25], 1)])
        select.callback = self._picked
        self.select = select
        self.add_item(select)

    async def _picked(self, interaction: discord.Interaction) -> None:
        kind, tmdb = self.select.values[0].split(":")
        await interaction.response.defer()
        await self.service.show_details(interaction, kind, int(tmdb))
        self.stop()


def pick_list(hits: list[Hit]) -> discord.Embed:
    """Numbered titles linking to TMDB, shown above the pick menu. Links only open the
    page; choosing still happens in the menu (menu options can't hold links)."""
    lines = [f"{n}. [{link_text(h.label())}]({h.tmdb_url})" for n, h in enumerate(hits[:25], 1)]
    return discord.Embed(description="\n".join(lines)[:4096], color=COLOR)


def season_note(season: Any, four_k: bool) -> str | None:
    """The season menu's description: episodes, and with 4K offered which copy is missing."""
    parts = [f"{season.episodes} episodes"] if season.episodes else []
    if four_k:
        regular, uhd = season.state() in REQUESTABLE, season.state(True) in REQUESTABLE
        if regular and not uhd:
            parts.append("only missing in regular quality")
        elif uhd and not regular:
            parts.append("only missing in 4K")
    return " · ".join(parts) or None


class RequestView(_Owned):
    def __init__(self, service: DiscordService, owner_id: int, item: Details, four_k: bool = False) -> None:
        """four_k: the member may request the 4K copy (adds a "Request in 4K" button)."""
        super().__init__(owner_id)
        self.service = service
        self.item = item
        self.four_k = four_k
        self.seasons: list[int] = []
        if item.media_type == "tv":
            missing = set(requestable_seasons(item)) | (set(requestable_seasons(item, True)) if four_k else set())
            if 1 < len(missing) <= 25:
                select = discord.ui.Select(
                    placeholder="Seasons (leave empty for every missing season)", min_values=0,
                    max_values=len(missing),
                    options=[discord.SelectOption(label=f"Season {s.number}", value=str(s.number),
                                                  description=season_note(s, four_k))
                             for s in item.seasons if s.number in missing])
                select.callback = self._seasons
                self.season_select = select
                self.add_item(select)
        button = discord.ui.Button(label=self._label(), style=discord.ButtonStyle.primary,
                                   disabled=not self._enabled())
        button.callback = self._request
        self.button = button
        self.add_item(button)
        self.button_4k: discord.ui.Button | None = None
        if four_k:
            button_4k = discord.ui.Button(label=self._label(True), style=discord.ButtonStyle.primary,
                                          disabled=not self._enabled(True))
            button_4k.callback = self._request_4k
            self.button_4k = button_4k
            self.add_item(button_4k)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary)
        cancel.callback = self._cancel
        self.add_item(cancel)
        # Link buttons open the page in a browser; they never reach the bot.
        for label, url in item.links():
            self.add_item(discord.ui.Button(label=label, url=url, style=discord.ButtonStyle.link, row=4))

    def _picked(self, four_k: bool = False) -> list[int]:
        """The picked seasons still missing in that quality (the menu lists seasons missing in either)."""
        missing = requestable_seasons(self.item, four_k)
        return [n for n in self.seasons if n in missing]

    def _enabled(self, four_k: bool = False) -> bool:
        return can_request(self.item, four_k) and (not self.seasons or bool(self._picked(four_k)))

    def _label(self, four_k: bool = False) -> str:
        suffix = " in 4K" if four_k else ""
        if self.item.media_type != "tv":
            return "Request" + suffix
        if not self.seasons:
            return "Request all missing seasons" + suffix
        n = len(self._picked(four_k))
        return f"Request {n} season{'s' if n != 1 else ''}{suffix}"

    async def _seasons(self, interaction: discord.Interaction) -> None:
        self.seasons = sorted(int(v) for v in self.season_select.values)
        self.button.label, self.button.disabled = self._label(), not self._enabled()
        if self.button_4k is not None:
            self.button_4k.label, self.button_4k.disabled = self._label(True), not self._enabled(True)
        await interaction.response.edit_message(view=self)

    async def _request_4k(self, interaction: discord.Interaction) -> None:
        await self._request(interaction, four_k=True)

    async def _request(self, interaction: discord.Interaction, four_k: bool = False) -> None:
        await interaction.response.edit_message(content="Sending the request…", view=None)
        seasons = self._picked(four_k) or None
        admin = await self.service.member_is_admin(interaction.user)
        result = await asyncio.to_thread(self.service.requests.submit, str(interaction.user.id), admin,
                                         self.item.media_type, self.item.tmdb_id, seasons, four_k)
        message = result.message
        if result.ok and result.row_id is not None:
            where = await self.service.announce_request(interaction.user.id, self.item, result.state or "pending",
                                                        result.row_id, seasons, four_k)
            if where:
                message += f" Posted in <#{where}>."
        await interaction.edit_original_response(content=message, view=None)
        self.stop()

    async def _cancel(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content="Nothing requested.", embed=None, view=None)
        self.stop()


def build_command(service: DiscordService, name: str) -> app_commands.Command:
    @app_commands.describe(title="Movie or TV show: type and pick a suggestion, or paste an IMDb, TMDB or TVDB link")
    async def request(interaction: discord.Interaction, title: str) -> None:
        await service.handle_request_command(interaction, title)

    command = app_commands.Command(name=name, description="Request a movie or TV show for the Plex server",
                                   callback=request)

    @command.autocomplete("title")
    async def suggest(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await service.request_suggestions(current, interaction)

    return command


class RequestCommands:
    """Request handlers of DiscordService (needs .requests, .run_db)."""

    requests: RequestService | None
    tvdb_pages: TvdbPages

    async def member_is_admin(self, user: Any) -> bool:
        return is_admin(user, (await self.run_db(app_settings.load)).admin_role_ids)

    def request_command_name(self, session: Any) -> str | None:
        """The name to register, or None while Seerr isn't set up."""
        if self.requests is None or not self.requests.configured():
            return None
        return app_settings.load(session).request_command_name

    async def request_suggestions(self, current: str, interaction: discord.Interaction | None = None
                                  ) -> list[app_commands.Choice[str]]:
        """Suggestions only for members who may request here (each search is a Seerr/TMDB call)."""
        if self.requests is None or len(current.strip()) < 2:
            return []
        member = None
        if interaction is not None:
            member = str(interaction.user.id)

            def allowed(s) -> bool:
                st = app_settings.load(s)
                admin = is_admin(interaction.user, st.admin_role_ids)
                if (st.request_visibility == "public" and st.request_channel_only
                        and str(interaction.channel_id) != st.request_channel_id):
                    return False
                try:
                    self.requests.may_request(s, member, admin)
                except RequestDenied:
                    return False
                return True

            if not await self.run_db(allowed):
                return []
            self._latest_suggestion[member] = interaction.id
            await asyncio.sleep(SUGGEST_SETTLE_SECONDS)
            if self._latest_suggestion.get(member) != interaction.id:
                return []  # the member typed on; Discord has already dropped this ask
        budget = AUTOCOMPLETE_SECONDS - (SUGGEST_SETTLE_SECONDS if interaction is not None else 0)
        try:
            lookup = media_links.parse(current)
        except media_links.LinkRejected as exc:
            return [app_commands.Choice(name=exc.short, value=LINK_HELP)]
        try:
            if lookup is not None and lookup.title:  # a TVDB name link: its page names the exact title
                started = time.monotonic()
                lookup = await asyncio.wait_for(asyncio.to_thread(self.tvdb_pages.resolve, lookup, TVDB_SECONDS),
                                                budget)
                budget -= time.monotonic() - started
            if lookup is not None and lookup.tmdb_id is not None:
                item = await asyncio.wait_for(asyncio.to_thread(self.requests.details, lookup.media_type,
                                                                lookup.tmdb_id), budget)
                return [app_commands.Choice(name=item.label(), value=item.key)]
            hits = await asyncio.wait_for(asyncio.to_thread(self.search_for, lookup, current, budget, member, 1),
                                          budget)
        except (TimeoutError, SeerrError) as exc:
            # A timeout's message is empty: say what it was.
            log.info("request suggestions for %r unavailable: %s", current[:50], str(exc) or "timed out")
            return []
        return [app_commands.Choice(name=h.label(), value=h.key) for h in hits[:25]]

    def search_for(self, lookup: media_links.Lookup | None, text: str, timeout: float | None, member: str | None,
                   pages: int) -> list[Hit]:
        """Search for what was typed or pasted: Seerr's id lookup for a link, its name for a
        TVDB name link (only that kind: movie or show), else the text."""
        if lookup is None:
            return self.requests.search(text, timeout, member, pages)
        if lookup.query:
            return self.requests.search(lookup.query, timeout, member, pages)
        return [h for h in self.requests.search(lookup.title or "", timeout, member, pages)
                if h.media_type == lookup.media_type]

    async def handle_request_command(self, interaction: discord.Interaction, title: str) -> None:
        name = getattr(getattr(interaction, "command", None), "name", None) or "request"
        if not await acknowledge(interaction, f"/{name}", self.timing):
            return
        if self.requests is None:
            await interaction.followup.send("Requests aren't set up yet. Ask an admin.", ephemeral=True)
            return
        uid = str(interaction.user.id)
        settings = await self.run_db(app_settings.load)
        admin = is_admin(interaction.user, settings.admin_role_ids)
        if (settings.request_visibility == "public" and settings.request_channel_only
                and str(interaction.channel_id) != settings.request_channel_id):
            log.info("request by %s refused: used in channel %s, not %s", uid, interaction.channel_id,
                     settings.request_channel_id)
            await interaction.followup.send(f"Please make requests in <#{settings.request_channel_id}>.",
                                            ephemeral=True)
            return

        def check(s):
            self.requests.requester(s, uid, admin)

        try:
            await self.run_db(check)
        except RequestDenied as exc:
            reason = str(exc)
            await self.run_db(lambda s: audit.record(s, f"discord:{uid}", "request_denied", "discord_user", uid,
                                                     reason=reason))
            await interaction.followup.send(reason, ephemeral=True)
            return
        picked = PICK.match(title.strip())
        if picked:
            await self.show_details(interaction, picked.group(1), int(picked.group(2)))
            return
        if title.strip() == LINK_HELP:
            await interaction.followup.send(media_links.HOW, ephemeral=True)
            return
        try:
            lookup = media_links.parse(title)
        except media_links.LinkRejected as exc:
            log.info("request by %s: link to %s refused", uid, exc.host or "?")
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        if lookup is not None and lookup.title:  # a TVDB name link: its page names the exact title
            lookup = await asyncio.to_thread(self.tvdb_pages.resolve, lookup, TVDB_SECONDS * 3)
        if lookup is not None and lookup.tmdb_id is not None:
            log.info("request by %s: %s link to %s %s", uid, lookup.site, lookup.media_type, lookup.tmdb_id)
            await self.show_details(interaction, lookup.media_type, lookup.tmdb_id)
            return
        if lookup is not None:
            log.info("request by %s: %s link, looking up %s", uid, lookup.site, lookup.query or repr(lookup.title))
        try:
            hits = await asyncio.to_thread(self.search_for, lookup, title, None, uid, 1 if lookup and lookup.query else 2)
        except SeerrError as exc:
            text = str(exc) if exc.status == 429 else f"Seerr isn't answering right now ({safe(str(exc), 200)})."
            await interaction.followup.send(text, ephemeral=True)
            return
        if not hits:
            text = (f"Nothing found for that {lookup.site} link. Check it's the title's own page, or type the title."
                    if lookup else f"Nothing found for **{safe(title, 100)}**.")
            await interaction.followup.send(text, ephemeral=True)
            return
        if lookup is not None and lookup.title:
            name, year = split_year(lookup.title)
            same = [h for h in hits if h.year == year] if year else hits
            same = [h for h in same if any(title_words(t) == title_words(name) for t in (h.title, h.original_title) if t)]
            if len(same) == 1:  # the TVDB link's name and year fit one title
                hits = same
        if len(hits) == 1:
            await self.show_details(interaction, hits[0].media_type, hits[0].tmdb_id)
            return
        await interaction.followup.send("Which one? Titles link to TMDB; choose in the menu.", embed=pick_list(hits),
                                        view=PickView(self, interaction.user.id, hits), ephemeral=True)

    async def show_details(self, interaction: discord.Interaction, media_type: str, tmdb_id: int) -> None:
        """Answer (or replace the menu) with the title's details and the Request button."""
        try:
            item = await asyncio.to_thread(self.requests.details, media_type, tmdb_id)
        except SeerrError as exc:
            await interaction.followup.send(f"Couldn't load that title from Seerr ({safe(str(exc), 200)}).",
                                            ephemeral=True)
            return
        admin = await self.member_is_admin(interaction.user)
        four_k = await asyncio.to_thread(self.requests.offers_4k, str(interaction.user.id), admin, media_type)
        view = RequestView(self, interaction.user.id, item, four_k)
        note = None if can_request(item) or (four_k and can_request(item, True)) else \
            "Nothing left to request for this title."
        if interaction.message is not None and interaction.type == discord.InteractionType.component:
            await interaction.edit_original_response(content=note, embed=embed(item, four_k), view=view)
        else:
            await interaction.followup.send(content=note or "", embed=embed(item, four_k), view=view, ephemeral=True)

    def _request_channel(self, channel_id: str | None) -> discord.TextChannel | None:
        """The requests channel if the bot can post (and edit/reply) there, else None (logged)."""
        client = getattr(self, "_client", None)
        if not channel_id or client is None or not client.is_ready():
            return None
        guild = client.get_guild(client.guild_id)
        channel = guild.get_channel(int(channel_id)) if guild else None
        if not isinstance(channel, discord.TextChannel):
            log.warning("requests channel %s not found; set it again in Settings → Requests", channel_id)
            return None
        p = channel.permissions_for(guild.me)
        missing = [n for n in ("view_channel", "send_messages", "embed_links", "read_message_history")
                   if not getattr(p, n, False)]
        if missing:
            log.warning("bot can't post requests in #%s: missing %s", channel.name, ", ".join(missing))
            return None
        return channel

    async def announce_request(self, user_id: int, item: Details, state: str, row_id: int,
                               seasons: list[int] | None, four_k: bool = False) -> str | None:
        """Public requests: post in the requests channel mentioning the member. Returns the channel id."""
        settings = await self.run_db(app_settings.load)
        if settings.request_visibility != "public":
            return None
        channel = self._request_channel(settings.request_channel_id)
        if channel is None:
            return None
        what = f"**{safe(item.title, 200)}**" + (f" ({item.year})" if item.year else "")
        if item.media_type == "tv":
            what += f", seasons {', '.join(map(str, seasons))}" if seasons else ", all missing seasons"
        if four_k:
            what += " in 4K"
        e = set_status(embed(item), state)
        try:
            msg = await channel.send(f"<@{user_id}> requested {what}", embed=e, view=link_view(item),
                                     allowed_mentions=discord.AllowedMentions(users=[discord.Object(user_id)],
                                                                              everyone=False, roles=False))
        except (discord.Forbidden, discord.HTTPException) as exc:
            log.warning("public request post in #%s failed: %s", channel.name, exc)
            return None
        await asyncio.to_thread(self.requests.set_post, row_id, str(channel.id), str(msg.id))
        log.info("request %s (%s%s) posted in #%s (message %s)", row_id, log_names.plain(item.title),
                 " in 4K" if four_k else "", channel.name, msg.id)
        return str(channel.id)

    async def send_notice(self, notice: Notice) -> bool:
        """Status change: reply to the public post (mentioning the member) and update its
        Status line; private requests (or a missing post/channel) get a DM instead."""
        if notice.channel_id and notice.message_id:
            channel = self._request_channel(notice.channel_id)
            if channel is not None:
                try:
                    post = await channel.fetch_message(int(notice.message_id))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                    log.info("request post %s gone (%s); replying without it", notice.message_id, exc)
                    post = None
                mention = discord.AllowedMentions(users=[discord.Object(int(notice.discord_user_id))],
                                                  everyone=False, roles=False)
                try:
                    if post is not None and post.embeds:
                        await post.edit(embed=set_status(post.embeds[0], notice.state))
                    await channel.send(f"<@{notice.discord_user_id}> {notice.text}", allowed_mentions=mention,
                                       reference=post.to_reference(fail_if_not_exists=False) if post else None)
                    log.info("request notice for %s posted in #%s", notice.discord_user_id, channel.name)
                    return True
                except (discord.Forbidden, discord.HTTPException) as exc:
                    log.warning("request notice in #%s failed (%s); sending a DM", channel.name, exc)
        return await self.send_dm(notice.discord_user_id, notice.text)

    async def send_dm(self, discord_user_id: str, text: str, what: str = "request notice", view: Any = None) -> bool:
        client = getattr(self, "_client", None)
        if client is None or not client.is_ready():
            log.info("%s for %s not sent: bot not connected", what, discord_user_id)
            return False
        try:
            user = client.get_user(int(discord_user_id)) or await client.fetch_user(int(discord_user_id))
            if view is not None:
                await user.send(text, view=view, allowed_mentions=discord.AllowedMentions.none())
            else:
                await user.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            log.info("%s for %s not sent: member doesn't accept DMs from the bot", what, discord_user_id)
            return False
        except (discord.NotFound, discord.HTTPException) as exc:
            log.warning("%s for %s not sent: %s", what, discord_user_id, exc)
            return False
        log.info("%s sent to %s", what, discord_user_id)
        return True
