"""A licensed copy is archived: kept, and nothing that reads it is allowed (ADR-0031).

The default policy's first rule denies every action that reads a copy whose access
basis names a subscription or licence. A deny is final, so neither an attested
upload nor an open licence gives those actions back.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from lab_assistant.contracts.policy import PolicyAction
from lab_assistant.domain.assets import AcquisitionRoute
from lab_assistant.domain.states import RightsState
from lab_assistant.policy.rights import (
    ARCHIVE_ONLY_DENIED,
    RightsRequest,
    default_open_access_policy,
    is_licensed_access,
)

NOW = datetime(2026, 12, 4, tzinfo=UTC)

#: What a plan asks for, as the acquisition planner does.
ASKED = frozenset(
    {
        PolicyAction.STORE_CONTENT,
        PolicyAction.PROCESS_LOCAL,
        PolicyAction.CREATE_EMBEDDINGS_LOCAL,
        PolicyAction.INDEX,
        PolicyAction.QUERY,
        PolicyAction.DISPLAY_EXCERPT,
        PolicyAction.EXPORT_EVIDENCE,
    }
)


def _request(
    *,
    access_basis: str | None,
    route: AcquisitionRoute,
    licence: str | None = None,
    attestation: str | None = None,
    actions: frozenset[PolicyAction] = ASKED,
) -> RightsRequest:
    return RightsRequest(
        workspace_id=uuid4(),
        subject_type="manifestation",
        subject_id=uuid4(),
        licence_expression=licence,
        access_basis=access_basis,
        route=route,
        user_attestation=attestation,
        requested_actions=actions,
        now=NOW,
    )


@pytest.mark.parametrize(
    ("access_basis", "licensed"),
    [
        ("institutional_subscription_copy", True),
        ("elsevier_article_api_subscription", True),
        ("Downloaded through the library subscription.", True),
        ("licensed_tdm", True),
        ("entitled-copy", True),
        ("open_access_copy", False),
        ("elsevier_article_api_open_access", False),
        ("author_shared_copy", False),
        ("unlicensed", False),
        ("https://www.sciencedirect.com/science/article/pii/S0000", False),
        (None, False),
    ],
)
def test_a_licensed_access_basis_is_told_by_its_words(access_basis, licensed) -> None:
    assert is_licensed_access(access_basis) is licensed


class TestAnUploadUnderASubscription:
    def test_is_kept_and_not_read(self) -> None:
        verdict = default_open_access_policy().evaluate(
            _request(
                access_basis="institutional_subscription_copy",
                route=AcquisitionRoute.USER_ASSISTED,
                attestation="Obtained through the library subscription.",
            )
        )
        assert PolicyAction.STORE_CONTENT in verdict.allowed_actions
        assert not verdict.allowed_actions & ARCHIVE_ONLY_DENIED
        assert verdict.state is RightsState.RESTRICTED
        assert verdict.matched_rule_ids[0] == "licensed-archive-only"

    def test_an_open_licence_does_not_give_reading_back(self) -> None:
        verdict = default_open_access_policy().evaluate(
            _request(
                access_basis="institutional_subscription_copy",
                route=AcquisitionRoute.USER_ASSISTED,
                licence="cc-by-4.0",
                attestation="Obtained through the library subscription.",
            )
        )
        assert PolicyAction.PROCESS_LOCAL not in verdict.allowed_actions
        assert PolicyAction.INDEX not in verdict.allowed_actions

    def test_no_model_transfer_even_when_asked(self) -> None:
        verdict = default_open_access_policy().evaluate(
            _request(
                access_basis="institutional_subscription_copy",
                route=AcquisitionRoute.USER_ASSISTED,
                attestation="Obtained through the library subscription.",
                actions=frozenset(
                    {PolicyAction.SEND_TO_EXTERNAL_MODEL, PolicyAction.REPLICATE_CONTENT}
                ),
            )
        )
        assert verdict.allowed_actions == frozenset()
        assert verdict.review_actions == frozenset()


class TestAnOpenUpload:
    def test_is_read_as_before(self) -> None:
        verdict = default_open_access_policy().evaluate(
            _request(
                access_basis="open_access_copy",
                route=AcquisitionRoute.USER_ASSISTED,
                attestation="From the publisher's open-access page.",
            )
        )
        assert {PolicyAction.PROCESS_LOCAL, PolicyAction.INDEX} <= verdict.allowed_actions


class TestTheLicensedRoute:
    def test_keeps_nothing_without_the_stewards_setting(self) -> None:
        verdict = default_open_access_policy().evaluate(
            _request(
                access_basis="elsevier_article_api_subscription",
                route=AcquisitionRoute.LICENSED_TDM,
                licence="unknown",
            )
        )
        assert PolicyAction.STORE_CONTENT not in verdict.allowed_actions

    def test_archives_with_it(self) -> None:
        verdict = default_open_access_policy(archive_licensed_content=True).evaluate(
            _request(
                access_basis="elsevier_article_api_subscription",
                route=AcquisitionRoute.LICENSED_TDM,
                licence="unknown",
            )
        )
        # Kept, and its record searchable as any paper's is; its text is not read.
        assert verdict.allowed_actions == {PolicyAction.STORE_CONTENT, PolicyAction.QUERY}
        assert verdict.review_actions == frozenset()
        assert verdict.state is RightsState.RESTRICTED

    def test_an_open_article_on_it_is_read_as_its_licence_allows(self) -> None:
        verdict = default_open_access_policy(archive_licensed_content=True).evaluate(
            _request(
                access_basis="elsevier_article_api_open_access",
                route=AcquisitionRoute.LICENSED_TDM,
                licence="cc-by-4.0",
            )
        )
        assert {PolicyAction.PROCESS_LOCAL, PolicyAction.INDEX} <= verdict.allowed_actions

    def test_the_setting_does_not_open_other_routes(self) -> None:
        verdict = default_open_access_policy(archive_licensed_content=True).evaluate(
            _request(
                access_basis="https://example.org/paper.pdf",
                route=AcquisitionRoute.OPEN_REPOSITORY,
                licence="unknown",
            )
        )
        assert PolicyAction.STORE_CONTENT not in verdict.allowed_actions
