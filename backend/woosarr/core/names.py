"""Friendly names next to ids in log lines from INFO up (Alerts, Logs page, log files).

"User: 284362693538742273" becomes "User: 284362693538742273 (@rWoot715)" and "library=4"
becomes "library=4 (Anime Movies)". The id stays, so a line can still be searched for. The names
come from WooSarr's own caches (Discord members, roles, channels and server; Plex users and
libraries; reaction posts), refreshed every minute by services/friendly_names.py. Code that logs
other kinds of ids writes "name (id)" itself: library() / libraries() / plex_user() / post(),
or the name it already has. An id with no name (a share, a request number) stays as it is.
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
_posts: dict[str, str] = {}  # reaction post id -> title

# Discord ids are 17-20 digit snowflakes, wherever they appear (also in discord.py's own messages).
_SNOWFLAKE = re.compile(r"(?<![\w.])(\d{17,20})(?![\w.])(?! \()")
# Plex user ids are short numbers, so only where the message says it's a Plex user.
_PLEX = re.compile(r"\b(plex_user[:=]|plex_user_id=|linked_plex=|user=)(\d{1,12})(?![\w.])(?! \()")
# Library ids are short numbers too: only after "library=".
_LIBRARY = re.compile(r"\b(library[=:]|library_id=)(\d{1,12})(?![\w.])(?! \()")
_POST = re.compile(r"\b(reaction_post[=:])(\d{1,12})(?![\w.])(?! \()")
# What annotate() adds, for grouping alerts: "<digits> (<name>)".
ADDED = re.compile(r"(?<=\d) \([^()\n]{1,120}\)")


def update(discord: dict[str, str] | None = None, plex: dict[str, str] | None = None,
           libraries: dict[str, str] | None = None, posts: dict[str, str] | None = None) -> None:
    global _discord, _plex, _libraries, _posts
    with _lock:
        if posts is not None:
            _posts = dict(posts)
        if discord is not None:
            _discord = dict(discord)
        if plex is not None:
            _plex = dict(plex)
        if libraries is not None:
            _libraries = dict(libraries)


def plain(name) -> str:
    """A name fit for "id (name)": one line, no parentheses (they'd end the bracket early), short."""
    return " ".join(str(name).replace("(", "[").replace(")", "]").split())[:80]


def remember_post(post_id, title: str) -> None:
    """A post saved just now is named in log lines before the next refresh."""
    global _posts
    with _lock:
        _posts = {**_posts, str(post_id): plain(title)}


def _with_id(name: str | None, ident) -> str:
    return f"{name} ({ident})" if name else str(ident)


def library(lib_id) -> str:
    """"Anime Movies (4)" (just "4" while the name isn't known)."""
    return _with_id(_libraries.get(str(lib_id)), lib_id)


def libraries(ids) -> str:
    """"Anime Movies (4), TV Shows (6)" for library ids, by name."""
    titles = _libraries
    ordered = sorted((str(i) for i in ids), key=lambda i: (titles.get(i, "~" + i).lower(), i))
    return ", ".join(_with_id(titles.get(i), i) for i in ordered) or "none"


def plex_user(plex_user_id, username: str | None = None) -> str:
    """"Cetius78 (29145919)"; username: when the caller already has it."""
    name = username or _plex.get(str(plex_user_id), "").removeprefix("Plex ") or None
    return _with_id(name, plex_user_id)


def post(post_id, title: str | None = None) -> str:
    """"3 (Movie Night roles)" for a reaction post: id first, as annotate() writes ids, so alert rules
    can still read the number (self_resolve: "reaction post 3 ... not published")."""
    name = plain(title) if title else _posts.get(str(post_id))
    return f"{post_id} ({name})" if name else str(post_id)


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
    post_titles = _posts
    if post_titles:
        text = _POST.sub(lambda m: f"{m[1]}{m[2]} ({post_titles[m[2]]})" if m[2] in post_titles else m[0], text)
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
