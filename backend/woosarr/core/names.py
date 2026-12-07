"""Friendly names next to ids in log lines from INFO up (Alerts, Logs page, log files).

"User: 284362693538742273" becomes "User: 284362693538742273 (@rWoot715)" and "library=4"
becomes "library=4 (Anime Movies)". The id stays, so a line can still be searched for. The names
come from WooSarr's own caches (Discord members, roles, channels and server; Plex users and
libraries), refreshed every minute by services/friendly_names.py. Code that logs lists of
libraries or users writes their names with library_names() / user_names().
Alerts group repeats by message with numbers and these names left out (error_digest.normalize).
"""

from __future__ import annotations

import logging
import re
import threading

from woosarr.core.redaction import escape_args

_lock = threading.Lock()
_discord: dict[str, str] = {}  # snowflake -> "@member", "role X", "#channel", "server X"
_plex: dict[str, str] = {}  # Plex user id -> "Plex username"
_libraries: dict[str, str] = {}  # Plex library id -> title

# Discord ids are 17-20 digit snowflakes, wherever they appear (also in discord.py's own messages).
_SNOWFLAKE = re.compile(r"(?<![\w.])(\d{17,20})(?![\w.])(?! \()")
# Plex user ids are short numbers, so only where the message says it's a Plex user.
_PLEX = re.compile(r"\b(plex_user[:=]|plex_user_id=|linked_plex=|user=)(\d{1,12})(?![\w.])(?! \()")
# Library ids are short numbers too: only after "library=".
_LIBRARY = re.compile(r"\b(library=|library_id=)(\d{1,12})(?![\w.])(?! \()")
# What annotate() adds, for grouping alerts: "<digits> (<name>)".
ADDED = re.compile(r"(?<=\d) \([^()\n]{1,120}\)")


def update(discord: dict[str, str] | None = None, plex: dict[str, str] | None = None,
           libraries: dict[str, str] | None = None) -> None:
    global _discord, _plex, _libraries
    with _lock:
        if discord is not None:
            _discord = dict(discord)
        if plex is not None:
            _plex = dict(plex)
        if libraries is not None:
            _libraries = dict(libraries)


def library_names(ids) -> str:
    """"Anime Movies, TV Shows" for library ids (an id whose name isn't known yet stays an id)."""
    titles = _libraries
    return ", ".join(sorted((titles.get(str(i), str(i)) for i in ids), key=str.lower)) or "none"


def user_names(ids) -> str:
    """"Cetius78, Covert24" for Plex user ids."""
    users = _plex
    return ", ".join(users.get(str(i), str(i)).removeprefix("Plex ") for i in ids) or "none"


def snapshot() -> dict[str, str]:
    """The current Discord id -> name map (members, roles, channels, server, bot)."""
    return _discord


def annotate(text: str) -> str:
    discord_names, plex_names = _discord, _plex  # one consistent snapshot, no lock needed to read
    if discord_names:
        text = _SNOWFLAKE.sub(lambda m: f"{m[1]} ({discord_names[m[1]]})" if m[1] in discord_names else m[1], text)
    if plex_names:
        text = _PLEX.sub(lambda m: f"{m[1]}{m[2]} ({plex_names[m[2]]})" if m[2] in plex_names else m[0], text)
    library_titles = _libraries
    if library_titles:
        text = _LIBRARY.sub(lambda m: f"{m[1]}{m[2]} ({library_titles[m[2]]})" if m[2] in library_titles else m[0],
                            text)
    return text


class NamesFilter(logging.Filter):
    """Adds names to INFO and above before they're written (runs before redaction). DEBUG is
    left alone: it's high-volume Plex/Discord/HTTP detail."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.INFO:
            return True
        escape_args(record)  # before the values are folded into the message (core/redaction.py)
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a malformed log call must never break logging
            return True
        named = annotate(message)
        if named != message:
            record.msg, record.args = named, None
        return True
