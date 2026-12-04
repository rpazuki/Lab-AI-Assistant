"""Through the fetch and the parse: an Elsevier paper arrives as XML and keeps its sections.

The acquisition handler offers every paper to every connector that acquires. The
Elsevier connector asks its API only about Elsevier's papers, and declines the rest
without a request; a decline is not an attempt, so the paper's record says nothing
about a source that was never asked.
"""

from __future__ import annotations

import httpx
import pytest
from test_fetching import OPEN, _Lab
from test_scope_deletion import DeletionLab

from lab_assistant.adapters.connectors.elsevier import ElsevierArticleConnector
from lab_assistant.application.acquisition import AcquisitionHandler
from lab_assistant.application.parsing import ParsingHandler, ParsingService
from lab_assistant.contracts.parsing import ELSEVIER_ARTICLE_XML, NodeKind
from lab_assistant.contracts.policy import PolicyAction
from lab_assistant.contracts.stage import StageCommand, StageName, StageStatus
from lab_assistant.domain.workspace import Role
from lab_assistant.testing import build_harness, make_actor
from tests.contract.test_elsevier import DOI, TITLE, _article


@pytest.fixture
async def lab():
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=_article())

    connector = ElsevierArticleConnector(
        request_identity="test",
        contact="lab@example.invalid",
        api_key="test-key-value",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )
    harness = build_harness(connectors={"elsevier": connector})
    owner = await harness.accounts.create_user(
        email="steward@lab.invalid", password="a-long-passphrase"
    )
    workspace, _ = await harness.accounts.create_workspace(
        slug="rla-lab", display_name="RLA Lab", owner_user_id=owner.id
    )
    actor = make_actor(user_id=owner.id, workspace_id=workspace.id, role=Role.ADMIN)
    lab = _Lab(harness, actor, acquirer=None)  # type: ignore[arg-type]
    scopes = DeletionLab(harness, actor)
    lab.run_id = (await scopes.run(await scopes.scope())).id
    lab.requests = requests  # type: ignore[attr-defined]
    return lab


async def test_an_elsevier_paper_is_fetched_as_xml_and_parsed_into_its_sections(lab) -> None:
    plan = await lab.plan(await lab.paper(DOI, licence="cc-by-4.0", title=TITLE), OPEN)
    result = await lab.fetch(plan)
    assert result.status is StageStatus.SUCCEEDED, result
    context = lab.harness.context
    async with context.uow_factory() as uow:
        [asset] = await uow.assets.list_assets(lab.ws, work_id=plan.work_id)
        decision = await uow.policies.get_rights_decision(lab.ws, asset.rights_decision_id)
    assert asset.media_type_detected == ELSEVIER_ARTICLE_XML
    assert asset.identity_verified and asset.metadata["identity_basis"] == "identifier"
    assert decision is not None and decision.licence_expression == "cc-by-4.0"
    assert decision.permits(PolicyAction.STORE_CONTENT)

    parsed = await ParsingHandler(context).execute(
        StageCommand(
            stage=StageName.PARSING,
            workspace_id=lab.ws,
            actor_id=lab.actor.user_id,
            inputs={"asset_id": str(asset.id)},
        )
    )
    assert parsed.status is StageStatus.SUCCEEDED, parsed
    async with context.uow_factory() as uow:
        [rendition] = await uow.renditions.list_renditions(lab.ws, asset_id=asset.id)
    document = await ParsingService(context).load_document(lab.ws, rendition)
    assert document.format == "elsevier"
    sections = [n.label for n in document.walk() if n.kind is NodeKind.SECTION]
    assert sections == ["1 Introduction", "2 Materials and methods", "2.1 Strains"]


async def test_another_publishers_paper_costs_no_request_and_no_attempt(lab) -> None:
    plan = await lab.plan(
        await lab.paper("10.1371/journal.pone.0000001", licence="cc-by-4.0"), OPEN
    )
    await lab.fetch(plan)
    assert lab.requests == []
    async with lab.harness.context.uow_factory() as uow:
        assert await uow.assets.list_attempts(lab.ws, plan_id=plan.id) == []


async def test_the_publisher_discovery_recorded_brings_its_api_in(lab) -> None:
    """A society journal under Elsevier, with a DOI prefix of its own."""
    work = await lab.paper("10.9999/society.2024.7", licence="cc-by-4.0", title=TITLE)
    await lab.learn(work, "10.9999/society.2024.7", publisher="Elsevier BV")
    plan = await lab.plan(work, OPEN)
    await AcquisitionHandler(lab.harness.context).execute(
        StageCommand(
            stage=StageName.ACQUISITION,
            workspace_id=lab.ws,
            actor_id=lab.actor.user_id,
            inputs={"plan_id": str(plan.id)},
        )
    )
    [request] = lab.requests
    assert request.url.path.endswith("/doi/10.9999/society.2024.7")
