"""Admin-editable settings stored in the database (plan P7-05, D12, Q1).

Unlike core/config.py (process env), these change at runtime from the UI. They
are one validated JSON document under settings.key = "app".
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from woosarr.db.models import Setting
from woosarr.services import invite_welcome as welcome
from woosarr.services import link_help_text as help_text

KEY = "app"
# Slash commands WooSarr always registers; the request command can't reuse these names.
FIXED_COMMANDS = frozenset({"link", "unlink", "invite", "help"})


def upgrade(doc: dict[str, Any]) -> dict[str, Any]:
    """Settings renamed since they were stored or exported, in their current names. Unknown keys are
    refused (extra="forbid"), so a stored document with an old name would no longer load.
    request_4k_role_ids (one list, develop 2026-12-23) -> request_4k_movie_role_ids and
    request_4k_tv_role_ids (owner 2026-12-23: separate roles for 4K movies and shows)."""
    if "request_4k_role_ids" not in doc:
        return doc
    doc = dict(doc)
    old = doc.pop("request_4k_role_ids")
    doc.setdefault("request_4k_movie_role_ids", old)
    doc.setdefault("request_4k_tv_role_ids", old)
    return doc


class AppSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A fresh install only logs intended changes until an admin turns this off.
    dry_run: bool = True
    reconcile_interval_minutes: int = Field(15, ge=5, le=1440)
    # Members who leave the Discord server: drop role-derived access (keep manual
    # + exempt), or leave their access untouched.
    leave_policy: Literal["drop_role_access", "keep_all"] = "drop_role_access"
    # Members who run /unlink: same choices as leave_policy.
    unlink_policy: Literal["drop_role_access", "keep_all"] = "drop_role_access"
    # Discord roles whose members count as admins in /invite, /link and /request. Empty: the
    # server owner and members whose roles grant Manage Server or Administrator. Set: the server
    # owner and members with one of these roles (Discord permissions no longer count).
    admin_role_ids: list[str] = Field(default_factory=list, max_length=50)
    # Discord roles whose members may /invite themselves (admins can always invite).
    invite_role_ids: list[str] = Field(default_factory=list, max_length=50)
    # Every member may /invite themselves (overrides invite_role_ids).
    invite_all_members: bool = False
    # DM the member when their invite is accepted (services/invite_welcome.py). The main text is
    # always sent; each optional part only when it applies, and an empty one is left out.
    invite_welcome: bool = True
    invite_welcome_text: str = Field(welcome.DEFAULT_TEXT, min_length=1, max_length=welcome.MAX_PART)
    invite_welcome_verify_text: str = Field(welcome.DEFAULT_VERIFY, max_length=welcome.MAX_PART)
    invite_welcome_verify_needed_text: str = Field(welcome.DEFAULT_VERIFY_NEEDED, max_length=welcome.MAX_PART)
    invite_welcome_find_server_text: str = Field(welcome.DEFAULT_FIND_SERVER, max_length=welcome.MAX_PART)
    # DM members without a linked Plex account when they react to a reaction post: how to link, or
    # how to get an invite (services/link_help.py; at most once a week per member).
    reaction_link_dm: bool = False
    # Its parts (services/link_help_text.py): main text always, then the invite or no-invite part
    # (whether they may invite themselves), then the closing; an empty part is left out.
    reaction_link_dm_text: str = Field(help_text.DEFAULT_TEXT, min_length=1, max_length=help_text.MAX_PART)
    reaction_link_dm_invite_text: str = Field(help_text.DEFAULT_INVITE, max_length=help_text.MAX_PART)
    reaction_link_dm_no_invite_text: str = Field(help_text.DEFAULT_NO_INVITE, max_length=help_text.MAX_PART)
    reaction_link_dm_closing_text: str = Field(help_text.DEFAULT_CLOSING, max_length=help_text.MAX_PART)
    # The link / invite buttons (in that DM and under reaction posts): label and Discord colour.
    link_button_label: str = Field(help_text.DEFAULT_LINK_LABEL, min_length=1, max_length=help_text.MAX_LABEL)
    link_button_style: Literal["primary", "secondary", "success", "danger"] = "primary"
    invite_button_label: str = Field(help_text.DEFAULT_INVITE_LABEL, min_length=1, max_length=help_text.MAX_LABEL)
    invite_button_style: Literal["primary", "secondary", "success", "danger"] = "success"
    # Which button comes first (each is on its own row).
    button_order: Literal["link_first", "invite_first"] = "link_first"
    # Roles the bot keeps in step with each member's Plex link (None = off).
    verified_role_id: str | None = Field(None, pattern=r"^\d{5,25}$")
    unverified_role_id: str | None = Field(None, pattern=r"^\d{5,25}$")
    linked_role_id: str | None = Field(None, pattern=r"^\d{5,25}$")
    # R4: optionally treat username-only (unverified) links as not linked.
    ignore_unverified_links: bool = False
    # Who may /link by typing a Plex username (unverified). Plex sign-in is always offered.
    username_link_all_members: bool = True
    username_link_role_ids: list[str] = Field(default_factory=list, max_length=50)
    # A Plex account shared by a family can have several linked members; its libraries are
    # the union of their roles. Who may add a member to an account someone is already
    # verified on: admins only, or also a member who signs in with that Plex account.
    family_link_mode: Literal["admin", "verified"] = "admin"
    link_cooldown_seconds: int = Field(300, ge=0, le=86400)
    # None = use WOOSARR_LOG_LEVEL.
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] | None = None
    audit_retention_days: int = Field(365, ge=7, le=3650)
    # Local password login; can only be turned off once an SSO admin has signed in.
    local_login_enabled: bool = True
    # Public address of WooSarr (e.g. https://woosarr.example.com) for SSO redirect
    # URIs; empty = the address the browser used.
    public_url: str = Field("", max_length=300, pattern=r"^(|https?://[^\s/]+(/[^\s]*)?)$")
    # Ask GitHub now and then whether a newer build exists (services/updates.py).
    update_check: bool = True
    # How often, in minutes (6 h by default; one or two GitHub API requests per check, of 60 an hour).
    update_check_minutes: Literal[360, 180, 60, 30, 15, 5] = 360
    # The bot's custom status in Discord (under its name in the member list); empty = none.
    bot_status: str = Field("Try /help for help", max_length=128)
    # Leave deleted things out of the web UI's lists: libraries missing on the Plex server, roles
    # deleted in Discord, Plex users no longer shared with, requests removed in Seerr.
    hide_deleted: bool = True
    # Requests through Seerr (P13-01). Name of the slash command, without the "/";
    # change it if another bot in the server already has /request.
    request_command_name: str = Field("request", pattern=r"^[a-z0-9_-]{1,32}$")
    # Linked members may request; restrict to roles by turning request_all_members off.
    request_all_members: bool = True
    request_role_ids: list[str] = Field(default_factory=list, max_length=50)
    # Only members whose link is verified (Plex sign-in) may request as their Seerr user.
    request_require_verified: bool = True
    # Create the member's Seerr user from Plex when it doesn't exist yet.
    request_import_users: bool = True
    # DM the member when their request is approved, declined or becomes available.
    request_notify: bool = True
    # Ask Seerr to send a failed request to Radarr/Sonarr again, 1 h, 6 h and 24 h after it failed;
    # the member hears of the failure only once every try has failed.
    request_auto_retry: bool = True
    # private: only the member sees the request (status by DM). public: the request is
    # posted in request_channel_id mentioning the member, and status updates are replies there.
    request_visibility: Literal["private", "public"] = "private"
    request_channel_id: str | None = Field(None, pattern=r"^\d{5,25}$")
    # Public only: the request command works only in request_channel_id.
    request_channel_only: bool = False
    # 4K requests (Seerr's 4K Radarr/Sonarr): members with one of request_4k_movie_role_ids (movies) or
    # request_4k_tv_role_ids (shows), and Discord admins, get a "Request in 4K" button, for the types
    # Seerr has a default 4K server for. Seerr's own 4K permission still applies to the member's Seerr user.
    request_4k: bool = False
    request_4k_movie_role_ids: list[str] = Field(default_factory=list, max_length=50)
    request_4k_tv_role_ids: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="before")
    @classmethod
    def _renamed(cls, data: Any) -> Any:
        return upgrade(data) if isinstance(data, dict) else data

    @model_validator(mode="after")
    def _public_needs_channel(self) -> AppSettings:
        if self.request_visibility == "public" and not self.request_channel_id:
            raise ValueError("public requests need a channel (request_channel_id)")
        return self

    @field_validator("bot_status")
    @classmethod
    def _one_line(cls, v: str) -> str:
        return " ".join(v.split())

    @field_validator("invite_welcome_text", "invite_welcome_verify_text", "invite_welcome_verify_needed_text",
                     "invite_welcome_find_server_text")
    @classmethod
    def _known_placeholders(cls, v: str) -> str:
        if bad := welcome.unknown_placeholders(v):
            raise ValueError(f"unknown placeholder {', '.join('{' + b + '}' for b in bad)}; use "
                             + ", ".join("{" + p + "}" for p in welcome.PLACEHOLDERS))
        return v.strip()

    @field_validator("reaction_link_dm_text", "reaction_link_dm_invite_text", "reaction_link_dm_no_invite_text",
                     "reaction_link_dm_closing_text")
    @classmethod
    def _known_help_placeholders(cls, v: str) -> str:
        if bad := help_text.unknown_placeholders(v):
            raise ValueError(f"unknown placeholder {', '.join('{' + b + '}' for b in bad)}; use "
                             + ", ".join("{" + p + "}" for p in help_text.PLACEHOLDERS))
        return v.strip()

    @field_validator("link_button_label", "invite_button_label")
    @classmethod
    def _label(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("a button needs a label")
        return v

    @field_validator("request_command_name")
    @classmethod
    def _not_a_fixed_command(cls, v: str) -> str:
        if v in FIXED_COMMANDS:
            raise ValueError(f"/{v} is already one of WooSarr's commands")
        return v


def load(session: Session) -> AppSettings:
    row = session.get(Setting, KEY)
    return AppSettings.model_validate(row.value) if row else AppSettings()


def update(session: Session, changes: dict[str, Any]) -> AppSettings:
    """Validate the merged document; nothing is written if validation fails."""
    merged = load(session).model_dump() | changes
    new = AppSettings.model_validate(merged)
    row = session.get(Setting, KEY)
    if row is None:
        session.add(Setting(key=KEY, value=new.model_dump()))
    else:
        row.value = new.model_dump()
    return new
