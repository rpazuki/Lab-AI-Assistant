"""Reading a site's ``robots.txt`` the way its authors expect it to be read.

The connector docs promise that no fetch ignores ``robots.txt``, and
``robots_blocked`` has long been a permanent outcome that nothing produced. This
is what produces it. Ported from pacq, the tool that fetched the lab's corpus
before this did, with the two lessons its live runs paid for.

**Longest match wins, not first match.** ``urllib.robotparser`` implements the
1994 draft, where the first matching rule decides. Springer's file opens with
``Disallow: /`` and then lists some thirty ``Allow:`` prefixes, ``/content/``
among them, the shape every large publisher uses. Read first-match, that says
"nothing is permitted", the opposite of what it says; pacq's first live run lost
508 Springer papers to it. RFC 9309 specifies the longest matching pattern, with
``Allow`` winning a tie, and that is what this implements.

**A site that refuses to show its policy is not taken to have none.** RFC 9309
lets a crawler read any 4xx as "no rules", which is right for a 404. For a 401,
403 or 451 it is the letter of the rule used against its purpose: ScienceDirect
answers ``/robots.txt`` with a 403 block page while the file itself says
``Disallow: /``. So a refusal reads as "disallow everything". A missing file,
or a page that is not a robots file at all, permits everything, as the standard
says. A bot check or a rate limit on the file says nothing about the policy:
the caller treats it as the site pushing back, and asks again later.

Rules are cached per origin for a day (RFC 9309 §2.4), in each worker. That is
a cache of what the site published, not rate state: each fetch of the file is
still paced through the site's shared budget.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

__all__ = [
    "DENY_ALL",
    "REFUSAL_STATUSES",
    "RobotsCache",
    "Rules",
    "agent_token",
    "is_robots_text",
    "rules_from",
]

#: What a site that will not show its policy is taken to have said.
DENY_ALL = "User-agent: *\nDisallow: /"

#: Answers that refuse to show the policy, as opposed to there being none.
REFUSAL_STATUSES = frozenset({401, 403, 451})

#: How much of a file is read. RFC 9309 §2.5 asks a crawler to parse at least 500 KiB.
MAX_BYTES = 512 * 1024

#: How long a site's rules are trusted before the file is read again (RFC 9309 §2.4).
TTL_SECONDS = 24 * 60 * 60

_DIRECTIVE = re.compile(r"^\s*([a-zA-Z-]+)\s*:\s*(.*?)\s*$")
_TOKEN = re.compile(r"[a-z0-9_.-]+")


@dataclass
class _Group:
    """One ``User-agent`` block: who it addresses and what it permits."""

    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)


@dataclass
class Rules:
    """The rules of one site's ``robots.txt``, applied per RFC 9309."""

    groups: list[_Group] = field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> Rules:
        """Read a file into groups. One with no usable directives permits everything."""
        groups: list[_Group] = []
        current: _Group | None = None
        expecting_agent = False
        for raw in text.splitlines():
            match = _DIRECTIVE.match(raw.split("#", 1)[0])
            if not match:
                continue
            name, value = match.group(1).lower(), match.group(2)
            if name == "user-agent":
                if current is None or not expecting_agent:
                    current = _Group()
                    groups.append(current)
                    expecting_agent = True
                current.agents.append(value.lower())
            elif name in {"allow", "disallow"} and current is not None:
                expecting_agent = False
                # "Disallow:" with no value is the documented way to permit everything.
                if name == "disallow" and not value:
                    continue
                current.rules.append((name == "allow", value))
        return cls(groups=groups)

    def group_for(self, token: str) -> _Group | None:
        """The block addressing this agent, a named one before ``*``."""
        wildcard = None
        for group in self.groups:
            for agent in group.agents:
                if agent == "*":
                    wildcard = wildcard or group
                elif agent and (token == agent or token.startswith(agent)):
                    return group
        return wildcard

    def allowed(self, token: str, path: str) -> bool:
        """Whether ``path`` (with its query) may be fetched by the agent ``token``.

        The most specific rule wins, measured by pattern length, and ``Allow`` wins
        a tie.
        """
        group = self.group_for(token)
        if group is None:
            return True
        best_allow = best_deny = -1
        for permitted, pattern in group.rules:
            if not _matches(pattern, path):
                continue
            if permitted:
                best_allow = max(best_allow, len(pattern))
            else:
                best_deny = max(best_deny, len(pattern))
        return best_deny < 0 or best_allow >= best_deny


def _matches(pattern: str, path: str) -> bool:
    """A robots path pattern, honouring ``*`` and a trailing ``$``."""
    if not pattern:
        return False
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    if "*" not in body:
        return path == body if anchored else path.startswith(body)
    expression = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.match(expression + ("$" if anchored else ""), path) is not None


def agent_token(user_agent: str) -> str:
    """The product token a ``robots.txt`` group is matched against."""
    match = _TOKEN.match(user_agent.strip().lower())
    return match.group(0) if match else ""


def is_robots_text(text: str) -> bool:
    """Whether this looks like a robots file rather than a page served in its place.

    A block page or a soft 404 served as HTML is not a policy, and parsing one
    yields an empty, permissive rule set.
    """
    if not text or not text.strip():
        return False
    head = text[:4000].lower()
    if "<html" in head or "<!doctype" in head:
        return False
    return "user-agent:" in head or "disallow:" in head or "allow:" in head


def rules_from(status: int, body: bytes) -> Rules | None:
    """What a site's answer for ``/robots.txt`` says; ``None`` means no restrictions.

    For a definite answer only: the caller handles a rate limit, a bot check and a
    server error itself, since none of them says anything about the policy.
    """
    text = body[:MAX_BYTES].decode("utf-8", errors="replace") if 200 <= status < 300 else ""
    if is_robots_text(text):
        return Rules.parse(text)
    if status in REFUSAL_STATUSES:
        return Rules.parse(DENY_ALL)
    return None


@dataclass
class RobotsCache:
    """Each origin's rules, read at most once a day by this worker."""

    ttl_seconds: float = TTL_SECONDS
    clock: Callable[[], float] = time.monotonic
    _entries: dict[str, tuple[float, Rules | None]] = field(default_factory=dict)

    def get(self, origin: str) -> tuple[bool, Rules | None]:
        """``(known, rules)``: whether fresh rules are held for the origin, and them."""
        entry = self._entries.get(origin)
        if entry is None or self.clock() - entry[0] >= self.ttl_seconds:
            return False, None
        return True, entry[1]

    def put(self, origin: str, rules: Rules | None) -> None:
        self._entries[origin] = (self.clock(), rules)
