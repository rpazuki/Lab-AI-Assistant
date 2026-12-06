"""Through the fetch and the parse: an Elsevier paper arrives as XML and keeps its sections.

The acquisition handler offers every paper to every connector that acquires. The
Elsevier connector asks its API only about Elsevier's papers, and declines the rest
without a request; a decline is not an attempt, so the paper's record says nothing
about a source that was never asked.

A subscribed article the API serves to this network is a licensed copy: with the
steward's setting it is archived (kept, never parsed); without it, not kept at
all (ADR-0031).
"""

from __future__ import annotations

import httpx
import pytest
from test_fetching import OPEN, _Lab
from test_scope_deletion import DeletionLab

from lab_assistant.adapters.connectors.elsevier import ElsevierArticleConnector
from lab_assistant.application.acquisition import (
    AcquisitionHandler,
    licensed_route_available,
    parse_readiness,
)
from lab_assistant.application.fetching import FetchQueue
from lab_assistant.application.parsing import ParsingHandler, ParsingService
from lab_assistant.contracts.parsing import ELSEVIER_ARTICLE_XML, NodeKind
from lab_assistant.contracts.policy import PolicyAction
from lab_assistant.contracts.stage import StageCommand, StageName, StageStatus
from lab_assistant.domain.assets import AcquisitionRoute, is_archive_only
from lab_assistant.domain.states import TaskState
from lab_assistant.domain.tasks import Task
from lab_assistant.domain.workspace import Role
from lab_assistant.policy.rights import default_open_access_policy
from lab_assistant.testing import build_harness, make_actor
from tests.contract.test_elsevier import DOI, TITLE, _article

#: A paper no open route may fetch, with the licensed route before an upload.
LICENSED = (AcquisitionRoute.LICENSED_TDM, AcquisitionRoute.USER_ASSISTED)


@pytest.fixture
async def lab():
    return await _lab(_article())


@pytest.fixture
async def archiving():
    """The steward keeps licensed copies, and the API serves a subscribed article."""
    return await _lab(_article(open_access=False, licence=""), archive=True)


@pytest.fixture
async def not_archiving():
    """The API serves a subscribed article, and the steward has not said to keep one."""
    return await _lab(_article(open_access=False, licence=""))


async def _lab(content: bytes, *, archive: bool = False):
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=content)

    connector = ElsevierArticleConnector(
        request_identity="test",
        contact="lab@example.invalid",
        api_key="test-key-value",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )
    harness = build_harness(
        connectors={"elsevier": connector},
        rights_policy=default_open_access_policy(archive_licensed_content=archive),
    )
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


async def _waiting(lab, plan):
    """A fetch handed to a person, as an earlier fetcher left it."""
    context = lab.harness.context
    task = Task(
        id=context.new_id(),
        workspace_id=lab.ws,
        stage=StageName.ACQUISITION,
        state=TaskState.AWAITING_USER,
        input_fingerprint=str(context.new_id()),
        inputs={"plan_id": str(plan.id)},
        attempt=1,
        human_action_required="assisted acquisition required",
        created_at=context.now(),
    )
    async with context.uow_factory() as uow:
        await uow.tasks.add(task)
        stored = await uow.assets.get_plan(lab.ws, plan.id)
        stored.status = "assisted"
        stored.version += 1
        await uow.assets.update_plan(stored)
        await uow.commit()
    return task.id


async def _stored(lab, plan):
    context = lab.harness.context
    async with context.uow_factory() as uow:
        assets = await uow.assets.list_assets(lab.ws, work_id=plan.work_id)
        attempts = await uow.assets.list_attempts(lab.ws, plan_id=plan.id)
        decisions = {
            asset.id: await uow.policies.get_rights_decision(lab.ws, asset.rights_decision_id)
            for asset in assets
        }
    return assets, attempts, decisions


class TestALicensedCopy:
    async def test_is_archived_and_never_parsed(self, archiving) -> None:
        lab = archiving
        plan = await lab.plan(await lab.paper(DOI, title=TITLE), LICENSED)
        result = await lab.fetch(plan)
        assert result.status is StageStatus.SUCCEEDED, result
        assert result.metrics["archived"] is True
        # Nothing reads it: no parse is asked for.
        assert result.next_tasks == ()
        assert await lab.status(plan) == "archived"

        [asset], [attempt], decisions = await _stored(lab, plan)
        decision = decisions[asset.id]
        assert is_archive_only(asset)
        assert asset.media_type_detected == ELSEVIER_ARTICLE_XML
        assert attempt.route is AcquisitionRoute.LICENSED_TDM
        assert decision.access_basis == "elsevier_article_api_subscription"
        now = lab.harness.context.now()
        assert decision.permits(PolicyAction.STORE_CONTENT, now=now)
        for action in (
            PolicyAction.PROCESS_LOCAL,
            PolicyAction.INDEX,
            PolicyAction.CREATE_EMBEDDINGS_LOCAL,
            PolicyAction.SEND_TO_EXTERNAL_MODEL,
            PolicyAction.DISPLAY_EXCERPT,
            PolicyAction.REPLICATE_CONTENT,
        ):
            assert not decision.permits(action, now=now), action

    async def test_a_parse_asked_for_by_hand_is_refused(self, archiving) -> None:
        lab = archiving
        plan = await lab.plan(await lab.paper(DOI, title=TITLE), LICENSED)
        await lab.fetch(plan)
        [asset], _, decisions = await _stored(lab, plan)
        blockers = parse_readiness(
            asset=asset,
            rights=decisions[asset.id],
            now=lab.harness.context.now(),
            require_scan=False,
        )
        assert "rights decision does not permit local processing" in blockers

    async def test_met_on_an_open_route_is_archived_on_one_request(self, archiving) -> None:
        """Discovery said open, Elsevier says subscribed: asked once, and archived."""
        lab = archiving
        routes = (AcquisitionRoute.OPEN_REPOSITORY, *LICENSED)
        plan = await lab.plan(await lab.paper(DOI, licence="cc-by-4.0", title=TITLE), routes)
        await lab.fetch(plan)
        assert len(lab.requests) == 1
        assert await lab.status(plan) == "archived"
        [asset], [attempt], _ = await _stored(lab, plan)
        assert is_archive_only(asset)
        assert attempt.route is AcquisitionRoute.LICENSED_TDM

    async def test_an_open_article_on_the_licensed_route_is_used_as_usual(self) -> None:
        lab = await _lab(_article(), archive=True)
        plan = await lab.plan(await lab.paper(DOI, title=TITLE), LICENSED)
        result = await lab.fetch(plan)
        assert await lab.status(plan) == "acquired"
        [asset], _, _ = await _stored(lab, plan)
        assert not is_archive_only(asset)
        assert [task.stage for task in result.next_tasks] == [StageName.PARSING]

    async def test_is_not_kept_without_the_stewards_setting(self, not_archiving) -> None:
        lab = not_archiving
        plan = await lab.plan(await lab.paper(DOI, licence="cc-by-4.0", title=TITLE), OPEN)
        result = await lab.fetch(plan)
        assert result.status is StageStatus.AWAITING_USER
        assert await lab.status(plan) == "assisted"
        assets, [attempt], _ = await _stored(lab, plan)
        assert assets == []
        assert attempt.outcome.value == "entitlement_required"

    async def test_a_plan_left_with_the_route_keeps_nothing_once_it_is_off(
        self, not_archiving
    ) -> None:
        """The policy has the last word: a route planned earlier keeps nothing now."""
        lab = not_archiving
        plan = await lab.plan(await lab.paper(DOI, title=TITLE), LICENSED)
        await lab.fetch(plan)
        assets, [attempt], _ = await _stored(lab, plan)
        assert assets == []
        assert attempt.outcome.value == "licence_not_permitted"


class TestTheLicensedRoute:
    async def test_is_open_with_the_setting_and_a_source_that_serves_it(
        self, archiving, not_archiving
    ) -> None:
        assert licensed_route_available(archiving.harness.context)
        assert not licensed_route_available(not_archiving.harness.context)
        without_source = build_harness(
            rights_policy=default_open_access_policy(archive_licensed_content=True)
        )
        assert not licensed_route_available(without_source.context)

    async def test_fetch_included_gives_a_waiting_paper_the_route(self, archiving) -> None:
        lab = archiving
        context = lab.harness.context
        plan = await lab.plan(await lab.paper(DOI, title=TITLE), (AcquisitionRoute.USER_ASSISTED,))
        task_id = await _waiting(lab, plan)
        done = await FetchQueue(context, lab.harness.orchestrator).retry_waiting(lab.actor)
        assert done["licensed_route_added"] == 1 and done["requeued"] == 1
        async with context.uow_factory() as uow:
            stored = await uow.assets.get_plan(lab.ws, plan.id)
            task = await uow.tasks.get(lab.ws, task_id)
        assert stored.route_order == LICENSED
        assert stored.status == "planned"
        assert task.state is TaskState.READY

        await lab.fetch(stored)
        assert await lab.status(plan) == "archived"

        # Once given, it is not given again.
        again = await FetchQueue(context, lab.harness.orchestrator).retry_waiting(lab.actor)
        assert again["licensed_route_added"] == 0

    async def test_an_open_licence_found_later_still_adds_the_open_routes(self, archiving) -> None:
        lab = archiving
        context = lab.harness.context
        work = await lab.paper(DOI, title=TITLE)
        plan = await lab.plan(work, LICENSED)
        await _waiting(lab, plan)
        await lab.learn(work, DOI, licence="cc-by-4.0")
        done = await FetchQueue(context, lab.harness.orchestrator).retry_waiting(lab.actor)
        assert done["replanned"] == 1
        async with context.uow_factory() as uow:
            stored = await uow.assets.get_plan(lab.ws, plan.id)
        assert stored.route_order == (
            AcquisitionRoute.OPEN_ACCESS_API,
            AcquisitionRoute.OPEN_REPOSITORY,
            AcquisitionRoute.LICENSED_TDM,
            AcquisitionRoute.USER_ASSISTED,
        )
