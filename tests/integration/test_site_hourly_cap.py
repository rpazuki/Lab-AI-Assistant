"""A ceiling on requests to one site in any rolling hour, shared by every worker.

The pace a site is fetched at says how far apart two requests are; at the
default, half a request a second, that is 1,800 an hour at one publisher. pacq,
which fetched the lab's corpus first, measured what publishers tolerate and capped
each one per hour. These tests pin the same ceiling here: counted on the shared
budget row, rolling rather than reset on the hour, and deferring rather than
failing the paper that meets it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from lab_assistant.application.rate_limit import SitePacer, site_key
from lab_assistant.config import Settings
from lab_assistant.contracts.connector import RatePolicy
from lab_assistant.contracts.errors import ErrorClass, LabAssistantError
from lab_assistant.domain.tasks import RateBudget
from lab_assistant.testing import build_harness

NOW = datetime(2026, 12, 3, 9, 0, 30, tzinfo=UTC)


def _budget() -> RateBudget:
    return RateBudget(key="site|x", tokens=100, refill_per_second=100, burst=100, updated_at=NOW)


def _take(budget: RateBudget, at: datetime, cap: int) -> tuple[bool, float]:
    granted, wait = budget.try_acquire(now=at, max_per_hour=cap)
    if granted:
        budget.release(now=at)
    return granted, wait


class TestTheRollingHour:
    def test_the_cap_is_met_and_the_wait_is_until_the_oldest_minute_leaves(self) -> None:
        budget = _budget()
        assert [_take(budget, NOW, 3)[0] for _ in range(3)] == [True, True, True]
        granted, wait = _take(budget, NOW + timedelta(minutes=10), 3)
        assert not granted
        # The three were in the minute 09:00; asked at 09:10:30, the hour has room
        # again at 10:00, when that minute leaves it.
        assert wait == pytest.approx(49 * 60 + 30)

    def test_the_hour_rolls_rather_than_resetting_on_the_clock(self) -> None:
        budget = _budget()
        assert _take(budget, NOW, 2)[0]
        assert _take(budget, NOW + timedelta(minutes=40), 2)[0]
        # An hour after the first, it has left; the second is still counted.
        later = NOW + timedelta(minutes=61)
        assert budget.requests_this_hour(now=later) == 1
        assert _take(budget, later, 2)[0]
        assert not _take(budget, later, 2)[0]

    def test_without_a_cap_nothing_is_counted(self) -> None:
        budget = _budget()
        for _ in range(5):
            granted, _ = budget.try_acquire(now=NOW)
            budget.release(now=NOW)
            assert granted
        assert budget.hour_counts == []

    def test_the_counts_survive_a_round_trip_through_storage(self) -> None:
        budget = _budget()
        _take(budget, NOW, 5)
        stored = RateBudget.model_validate(budget.model_dump(mode="json"))
        assert stored.requests_this_hour(now=NOW) == 1


@pytest.fixture
def harness():
    return build_harness(
        settings_overrides={
            # Fast enough that the pace never makes a test wait for real.
            "acquisition_site_requests_per_second": 1000.0,
            "acquisition_site_max_per_hour": 3,
            "acquisition_site_hourly_caps": {"journal.example": 2},
        }
    )


async def _ask(pacer: SitePacer, host: str, *, policy: RatePolicy | None = None) -> None:
    """One request to a site, then a second on the clock: the pace is not under test."""
    await pacer.enter(host, policy=policy)
    await pacer.leave(host, succeeded=True)
    pacer.context.clock.advance(1)  # type: ignore[attr-defined]


class TestSitesAreHeldToTheirCeiling:
    async def test_a_site_at_its_ceiling_is_deferred_not_failed(self, harness) -> None:
        pacer = SitePacer(harness.context)
        for _ in range(3):
            await _ask(pacer, "repo.example")
        with pytest.raises(LabAssistantError) as raised:
            await pacer.enter("repo.example")
        assert raised.value.error_class is ErrorClass.RATE_LIMITED
        assert raised.value.context["deferred"] is True
        # Other sites are not held up by it.
        await _ask(pacer, "other.example")
        # An hour on, it is asked again.
        harness.clock.advance(3601)
        await _ask(pacer, "repo.example")

    async def test_a_named_site_has_its_own_ceiling(self, harness) -> None:
        pacer = SitePacer(harness.context)
        for _ in range(2):
            await _ask(pacer, "journal.example")
        with pytest.raises(LabAssistantError):
            await pacer.enter("journal.example")
        async with harness.context.uow_factory() as uow:
            budget = await uow.tasks.get_rate_budget(site_key("journal.example"))
        assert budget is not None
        assert budget.requests_this_hour(now=harness.context.now()) == 2

    async def test_an_api_with_its_own_policy_keeps_its_own_ceiling(self, harness) -> None:
        """Unpaywall is asked as a program, at its own rate: not 3 an hour."""
        pacer = SitePacer(harness.context)
        api = RatePolicy(requests_per_second=1000.0, burst=10, max_concurrent=2)
        for _ in range(10):
            await _ask(pacer, "api.unpaywall.org", policy=api)
        # A ceiling named for its host still applies to it.
        assert pacer.policy_for("journal.example", api).max_per_hour == 2
        assert pacer.policy_for("api.unpaywall.org", api).max_per_hour is None


class TestTheSetting:
    @pytest.mark.parametrize(
        "written",
        [
            "link.springer.com=200, API.Elsevier.com=400",
            '{"link.springer.com": 200, "api.elsevier.com": 400}',
        ],
    )
    def test_both_spellings_are_read(self, written) -> None:
        settings = Settings(acquisition_site_hourly_caps=written)
        assert settings.acquisition_site_hourly_caps == {
            "link.springer.com": 200,
            "api.elsevier.com": 400,
        }

    def test_a_malformed_entry_is_refused(self) -> None:
        with pytest.raises(ValueError, match="host=number"):
            Settings(acquisition_site_hourly_caps="link.springer.com:200")

    def test_the_publishers_pacq_measured_are_capped_by_default(self) -> None:
        caps = Settings().acquisition_site_hourly_caps
        assert caps["link.springer.com"] == 200
        assert caps["api.elsevier.com"] == 400
