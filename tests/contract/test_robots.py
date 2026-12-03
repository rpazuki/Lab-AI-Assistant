"""A site's robots.txt is read before its PDF is asked for, and obeyed.

The rules are RFC 9309's, with the two lessons pacq's live runs paid for: the
longest matching rule wins (first-match would have refused every Springer PDF),
and a site that refuses to show its policy is not taken to have none.
"""

from __future__ import annotations

import httpx
import pytest

from lab_assistant.adapters.connectors.robots import (
    RobotsCache,
    Rules,
    agent_token,
    is_robots_text,
    rules_from,
)
from lab_assistant.contracts.connector import AcquisitionRequest
from lab_assistant.contracts.errors import ErrorClass, LabAssistantError
from tests.contract.test_scholarly_connectors import DOI, PDF, _Gate, _unpaywall

#: The shape of Springer's file: everything refused, then the reading paths allowed.
SPRINGER = """
User-agent: *
Disallow: /
Allow: /article/
Allow: /content/
Allow: /chapter/
Disallow: /content/pdf/private/
"""


class TestTheRules:
    def test_the_longest_rule_wins_not_the_first(self) -> None:
        rules = Rules.parse(SPRINGER)
        assert rules.allowed("lab-ai-assistant", "/content/pdf/10.1007/s1.pdf")
        assert not rules.allowed("lab-ai-assistant", "/search?query=yeast")
        assert not rules.allowed("lab-ai-assistant", "/content/pdf/private/x.pdf")

    def test_allow_wins_a_tie(self) -> None:
        rules = Rules.parse("User-agent: *\nDisallow: /papers/\nAllow: /papers/\n")
        assert rules.allowed("bot", "/papers/a.pdf")

    def test_wildcards_and_an_anchored_end(self) -> None:
        rules = Rules.parse("User-agent: *\nDisallow: /*.pdf$\n")
        assert not rules.allowed("bot", "/files/a.pdf")
        assert rules.allowed("bot", "/files/a.pdf?download=1")

    def test_a_group_naming_us_is_used_before_the_wildcard(self) -> None:
        text = "User-agent: *\nDisallow: /\n\nUser-agent: lab-ai-assistant\nAllow: /\n"
        assert Rules.parse(text).allowed("lab-ai-assistant", "/a.pdf")
        assert not Rules.parse(text).allowed("otherbot", "/a.pdf")

    def test_an_empty_disallow_permits_everything(self) -> None:
        assert Rules.parse("User-agent: *\nDisallow:\n").allowed("bot", "/a.pdf")

    def test_our_token_is_the_first_word_of_the_user_agent(self) -> None:
        assert agent_token("lab-ai-assistant (mailto:lab@example.invalid)") == "lab-ai-assistant"


class TestWhatAnAnswerSays:
    def test_a_missing_file_means_no_restrictions(self) -> None:
        assert rules_from(404, b"Not found") is None

    def test_a_page_served_in_the_files_place_is_not_a_policy(self) -> None:
        page = b"<!doctype html><html><body>Disallow: nothing here</body></html>"
        assert not is_robots_text(page.decode())
        assert rules_from(200, page) is None

    @pytest.mark.parametrize("status", [401, 403, 451])
    def test_a_refusal_to_show_the_policy_disallows_everything(self, status) -> None:
        rules = rules_from(status, b"<html>Access denied</html>")
        assert rules is not None and not rules.allowed("bot", "/a.pdf")

    def test_rules_are_kept_for_a_day(self) -> None:
        now = [0.0]
        cache = RobotsCache(clock=lambda: now[0])
        cache.put("https://a.example", None)
        assert cache.get("https://a.example") == (True, None)
        now[0] = 24 * 60 * 60
        assert cache.get("https://a.example") == (False, None)


REQUEST = AcquisitionRequest(
    identifiers=(DOI,), route="open_repository", target_url="https://journal.example/p.pdf"
)


class TestTheResolverObeysIt:
    async def test_a_disallowed_pdf_is_never_requested(self) -> None:
        seen: list[str] = []
        connector = _unpaywall(
            {
                "https://journal.example/robots.txt": httpx.Response(
                    200, text="User-agent: *\nDisallow: /p.pdf\n"
                ),
                "https://journal.example/p.pdf": httpx.Response(200, content=PDF),
                "https://api.unpaywall.org": httpx.Response(404),
            },
            seen,
        )
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(REQUEST)
        assert raised.value.error_class is ErrorClass.ROBOTS_BLOCKED
        assert raised.value.context["host"] == "journal.example"
        assert "https://journal.example/p.pdf" not in seen

    async def test_the_file_is_read_once_for_many_papers(self) -> None:
        seen: list[str] = []
        connector = _unpaywall(
            {
                "https://journal.example/robots.txt": httpx.Response(200, text=SPRINGER),
                "https://journal.example/content/": httpx.Response(200, content=PDF),
            },
            seen,
        )
        for name in ("a", "b"):
            await connector.acquire(
                AcquisitionRequest(
                    identifiers=(),
                    route="open_repository",
                    target_url=f"https://journal.example/content/{name}.pdf",
                )
            )
        assert seen.count("https://journal.example/robots.txt") == 1

    async def test_a_redirect_to_a_site_that_disallows_it_is_not_followed(self) -> None:
        seen: list[str] = []
        connector = _unpaywall(
            {
                "https://doi.example/x": httpx.Response(
                    302, headers={"location": "https://cdn.example/x.pdf"}
                ),
                "https://cdn.example/robots.txt": httpx.Response(
                    200, text="User-agent: *\nDisallow: /\n"
                ),
                "https://api.unpaywall.org": httpx.Response(404),
            },
            seen,
        )
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(
                AcquisitionRequest(
                    identifiers=(), route="open_repository", target_url="https://doi.example/x"
                )
            )
        assert raised.value.error_class is ErrorClass.ROBOTS_BLOCKED
        assert "https://cdn.example/x.pdf" not in seen

    async def test_a_site_refusing_its_policy_is_not_fetched_from(self) -> None:
        seen: list[str] = []
        connector = _unpaywall(
            {
                "https://journal.example/robots.txt": httpx.Response(403, text="Forbidden"),
                "https://api.unpaywall.org": httpx.Response(404),
            },
            seen,
        )
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(REQUEST)
        assert raised.value.error_class is ErrorClass.ROBOTS_BLOCKED
        assert "https://journal.example/p.pdf" not in seen

    async def test_a_site_that_is_down_is_asked_again_later_not_refused(self) -> None:
        """A server error says nothing about the policy: retryable, and not remembered."""
        seen: list[str] = []
        answers = iter([httpx.Response(503), httpx.Response(404)])

        def handle(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            seen.append(url)
            if url.endswith("/robots.txt"):
                return next(answers)
            if url.startswith("https://journal.example/"):
                return httpx.Response(200, content=PDF)
            return httpx.Response(404)

        connector = _unpaywall({}, [])
        connector.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(REQUEST)
        assert raised.value.error_class is ErrorClass.SOURCE_UNAVAILABLE
        assert "https://journal.example/p.pdf" not in seen
        raw = await connector.acquire(REQUEST)
        assert raw.content == PDF

    async def test_a_bot_check_on_the_file_rests_the_site(self) -> None:
        gate = _Gate()
        wall = httpx.Response(
            403,
            headers={"server": "cloudflare", "content-type": "text/html"},
            content=b"<title>Just a moment...</title>",
        )
        connector = _unpaywall(
            {
                "https://journal.example/robots.txt": wall,
                "https://api.unpaywall.org": httpx.Response(404),
            },
            [],
        )
        with pytest.raises(LabAssistantError) as raised:
            await connector.acquire(REQUEST, gate=gate)
        assert raised.value.error_class is ErrorClass.RATE_LIMITED
        assert ("journal.example", True, False) in gate.left
