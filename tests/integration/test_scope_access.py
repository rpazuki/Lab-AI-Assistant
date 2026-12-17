"""Access control per scope: who reaches which papers, and so which answers.

A scope is one thing however many versions it has, so access is granted on the
scope id. Admins are let through without a grant; everyone else needs one, for
their own account or for the role their membership carries.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_bulk_review import lab  # noqa: F401  (the fixture)
from test_scope_deletion import DeletionLab

from lab_assistant.application.retrieval import RetrievalService
from lab_assistant.application.scope_access import (
    ScopeAccessService,
    collection_work_ids,
    collections_behind_releases,
    collections_covering,
    reachable_collections,
    reachable_scope_ids,
    reachable_work_ids,
)
from lab_assistant.contracts.errors import NotFound, PolicyDenied, ValidationFailure
from lab_assistant.contracts.policy import (
    Effect,
    GrantSpec,
    PolicyAction,
    ResourceType,
    SubjectType,
)
from lab_assistant.domain.states import ReleaseState
from lab_assistant.domain.workspace import Role
from lab_assistant.testing import make_actor


@pytest.fixture
def scoped(lab) -> DeletionLab:  # noqa: F811
    return DeletionLab(lab.harness, lab.actor)


async def _grant(where, *, role: Role | None = None, user=None, scope_id, effect=Effect.ALLOW):
    context = where.harness.context
    async with context.uow_factory() as uow:
        await uow.policies.add_grant(
            GrantSpec(
                id=context.new_id(),
                workspace_id=where.actor.workspace_id,
                subject_type=SubjectType.ROLE if role else SubjectType.USER,
                subject_role=role.value if role else None,
                subject_id=None if role else user,
                resource_type=ResourceType.SCOPE,
                resource_id=scope_id,
                action=PolicyAction.QUERY,
                effect=effect,
                policy_basis="steward_decision",
            )
        )
        await uow.commit()


async def _actor(where, role: Role):
    """A caller carrying one role and the grants that name them or it.

    Built the way ``resolve_actor`` builds one — grants for the user, and grants
    for the role their membership carries — because a synthetic actor holding no
    grants would pass every case below by proving nothing.
    """
    ws = where.actor.workspace_id
    async with where.harness.context.uow_factory() as uow:
        grants = await uow.policies.list_grants(
            ws, subject_ids=[where.actor.user_id, ws], roles=[role.value]
        )
    return replace(
        make_actor(user_id=where.actor.user_id, workspace_id=ws, role=role),
        grants=tuple(grants),
    )


async def _reachable(where, role: Role):
    async with where.harness.context.uow_factory() as uow:
        return await reachable_work_ids(uow, where.harness.context, await _actor(where, role))


class TestWhoReachesAScope:
    async def test_with_no_scope_at_all_nobody_is_restricted(self, scoped) -> None:
        """An empty workspace restricts nothing: there is nothing to restrict."""
        assert await _reachable(scoped, Role.RESEARCHER) is None

    async def test_a_scope_with_no_grant_is_reached_by_nobody_but_an_admin(
        self, scoped: DeletionLab
    ) -> None:
        scope = await scoped.scope()
        run = await scoped.run(scope)
        paper = await scoped.screened("Yarrowia lipid factories")
        await scoped.found(run, paper)

        # `None` is "everything", which is what an admin gets without a grant.
        assert await _reachable(scoped, Role.ADMIN) is None
        assert await _reachable(scoped, Role.RESEARCHER) == set()

    async def test_a_role_grant_opens_one_scope_and_not_the_other(
        self, scoped: DeletionLab
    ) -> None:
        mine, theirs = await scoped.scope(), await scoped.scope()
        ours, hidden = await scoped.run(mine), await scoped.run(theirs, query="q-other")
        seen = await scoped.screened("Yarrowia lipid factories")
        unseen = await scoped.screened("Something else entirely")
        await scoped.found(ours, seen)
        await scoped.found(hidden, unseen)
        await _grant(scoped, role=Role.RESEARCHER, scope_id=mine.scope_id)

        assert await _reachable(scoped, Role.RESEARCHER) == {seen}
        # A reviewer holds a different role and was named by nothing.
        assert await _reachable(scoped, Role.REVIEWER) == set()

    async def test_every_version_of_a_scope_is_one_canopy(self, scoped: DeletionLab) -> None:
        """A grant is on the scope, so saving a new version never changes who reads it."""
        v1 = await scoped.scope()
        v2 = await scoped.scope(version=2, scope_id=v1.scope_id)
        theirs = await scoped.scope()
        first, second = await scoped.run(v1), await scoped.run(v2)
        hidden = await scoped.run(theirs, query="q-other")
        old_paper = await scoped.screened("Yarrowia lipid factories")
        new_paper = await scoped.screened("Yarrowia lipid factories, again")
        unseen = await scoped.screened("Something else entirely")
        await scoped.found(first, old_paper)
        await scoped.found(second, new_paper)
        await scoped.found(hidden, unseen)
        await _grant(scoped, role=Role.RESEARCHER, scope_id=v1.scope_id)

        # Granted once, on the canopy: both versions' papers, and only those.
        assert await _reachable(scoped, Role.RESEARCHER) == {old_paper, new_paper}

    async def test_reaching_every_scope_restricts_nothing_at_all(self, scoped: DeletionLab) -> None:
        """Not the same as "reaches every paper found by a scope".

        A paper that no scope found — an uploaded PDF, or one whose run was
        deleted — belongs to no canopy and so is restricted by none. Returning
        the set of scoped papers here would hide those from everyone but an
        admin, which is a loss nobody asked for.
        """
        only_scope = await scoped.scope()
        await scoped.found(await scoped.run(only_scope), await scoped.screened("Yarrowia"))
        await _grant(scoped, role=Role.RESEARCHER, scope_id=only_scope.scope_id)

        assert await _reachable(scoped, Role.RESEARCHER) is None

    async def test_an_explicit_deny_beats_a_role_grant_even_for_an_admin(
        self, scoped: DeletionLab
    ) -> None:
        """Admins are let through, but not past something written to stop them."""
        scope = await scoped.scope()
        await _grant(scoped, role=Role.ADMIN, scope_id=scope.scope_id, effect=Effect.DENY)

        async with scoped.harness.context.uow_factory() as uow:
            allowed = await reachable_scope_ids(
                uow, scoped.harness.context, await _actor(scoped, Role.ADMIN)
            )
        assert allowed == set()


class TestWhatAnAdminStillCannotReach:
    """The bypass waives the defaults, not the things written down.

    An admin needs no grant, which is what makes a workspace recoverable. It does
    not follow that an admin overrides a refusal someone recorded, nor an
    agreement with another institution.
    """

    async def test_an_explicit_deny_still_stops_them(self, scoped: DeletionLab) -> None:
        mine, theirs = await scoped.scope(), await scoped.scope()
        await _grant(scoped, role=Role.ADMIN, scope_id=mine.scope_id, effect=Effect.DENY)

        async with scoped.harness.context.uow_factory() as uow:
            allowed = await reachable_scope_ids(
                uow, scoped.harness.context, await _actor(scoped, Role.ADMIN)
            )

        assert allowed == {theirs.scope_id}


class TestHandingOutAccess:
    """Reading who may reach a scope, and changing it."""

    async def test_a_steward_may_read_the_rules_but_not_write_them(
        self, scoped: DeletionLab
    ) -> None:
        """Widening your own reach is an administrative act, not a curating one."""
        scope = await scoped.scope()
        service = ScopeAccessService(scoped.harness.context)
        steward = await _actor(scoped, Role.DATA_STEWARD)

        assert (await service.view(steward, scope.id))["rules"] == []
        with pytest.raises(PolicyDenied):
            await service.allow(steward, scope.id, role=Role.RESEARCHER)

    async def test_an_admin_grants_a_role_and_the_grant_takes_effect(
        self, scoped: DeletionLab
    ) -> None:
        mine, theirs = await scoped.scope(), await scoped.scope()
        paper = await scoped.screened("Yarrowia lipid factories")
        await scoped.found(await scoped.run(mine), paper)
        await scoped.found(await scoped.run(theirs, query="q-other"), await scoped.screened("Else"))
        service = ScopeAccessService(scoped.harness.context)
        admin = await _actor(scoped, Role.ADMIN)

        assert await _reachable(scoped, Role.RESEARCHER) == set()
        grant_id = await service.allow(admin, mine.id, role=Role.RESEARCHER)
        assert await _reachable(scoped, Role.RESEARCHER) == {paper}

        view = await service.view(admin, mine.id)
        assert [rule["subject_role"] for rule in view["rules"]] == ["researcher"]
        # Admins are not offered: the engine lets them through without a rule.
        assert "admin" not in [choice["name"] for choice in view["roles"]]

        await service.revoke(admin, mine.id, grant_id)
        assert await _reachable(scoped, Role.RESEARCHER) == set()

    async def test_a_rule_named_from_any_version_lands_on_the_canopy(
        self, scoped: DeletionLab
    ) -> None:
        v1 = await scoped.scope()
        v2 = await scoped.scope(version=2, scope_id=v1.scope_id)
        service = ScopeAccessService(scoped.harness.context)
        admin = await _actor(scoped, Role.ADMIN)

        await service.allow(admin, v2.id, role=Role.REVIEWER)

        # Asked from the other version, the same rule is there.
        assert [r["subject_role"] for r in (await service.view(admin, v1.id))["rules"]] == [
            "reviewer"
        ]

    async def test_a_rule_names_a_role_or_a_person_and_not_both(self, scoped: DeletionLab) -> None:
        scope = await scoped.scope()
        service = ScopeAccessService(scoped.harness.context)
        admin = await _actor(scoped, Role.ADMIN)

        with pytest.raises(ValidationFailure):
            await service.allow(admin, scope.id, role=Role.RESEARCHER, user_id=admin.user_id)
        with pytest.raises(ValidationFailure):
            await service.allow(admin, scope.id)


class TestTheCollectionsOnOffer:
    """The menu Ask and Search put in front of a member."""

    async def test_it_names_only_the_collections_that_member_may_ask_about(
        self, scoped: DeletionLab
    ) -> None:
        mine = await scoped.scope(name="Yarrowia lipolytica")
        theirs = await scoped.scope(name="Confidential partner programme")
        await _grant(scoped, role=Role.RESEARCHER, scope_id=mine.scope_id)

        async def menu(role: Role) -> list[str]:
            async with scoped.harness.context.uow_factory() as uow:
                versions = await reachable_collections(
                    uow, scoped.harness.context, await _actor(scoped, role)
                )
            return [version.name for version in versions]

        # Not merely unreadable: a menu that offered it would say it exists.
        assert await menu(Role.RESEARCHER) == ["Yarrowia lipolytica"]
        assert await menu(Role.REVIEWER) == []
        assert await menu(Role.ADMIN) == [theirs.name, mine.name]  # by name, folded

    async def test_a_collection_is_one_entry_however_many_versions_it_has(
        self, scoped: DeletionLab
    ) -> None:
        """And it is called what its newest version calls it."""
        first = await scoped.scope(name="Yarrowia")
        await scoped.scope(name="Yarrowia lipolytica", version=2, scope_id=first.scope_id)

        async with scoped.harness.context.uow_factory() as uow:
            versions = await reachable_collections(
                uow, scoped.harness.context, await _actor(scoped, Role.ADMIN)
            )

        assert [(v.scope_id, v.name) for v in versions] == [(first.scope_id, "Yarrowia lipolytica")]


class TestAskingWithinOneCollection:
    """Choosing a collection narrows what is read, and can never widen it."""

    async def _visible(self, scoped: DeletionLab, role: Role, scope_id=None) -> set:
        allowed, _denied = await RetrievalService(scoped.harness.context).visible_work_ids(
            await _actor(scoped, role), scope_id=scope_id
        )
        return set(allowed)

    async def test_it_keeps_the_answer_to_the_papers_that_collection_found(
        self, scoped: DeletionLab
    ) -> None:
        yeasts, bees = await scoped.scope(name="Yeasts"), await scoped.scope(name="Bees")
        lipids = await scoped.screened("Yarrowia lipid factories")
        foraging = await scoped.screened("Honeybee foraging range")
        await scoped.found(await scoped.run(yeasts), lipids)
        await scoped.found(await scoped.run(bees, query="q-bees"), foraging)

        assert await self._visible(scoped, Role.ADMIN) == {lipids, foraging}
        assert await self._visible(scoped, Role.ADMIN, yeasts.scope_id) == {lipids}
        assert await self._visible(scoped, Role.ADMIN, bees.scope_id) == {foraging}

    async def test_you_may_choose_exactly_what_the_menu_offered(self, scoped: DeletionLab) -> None:
        """The menu and the filter answer to one rule, so neither can drift.

        A collection on the menu that the filter then refused would read as the
        app being broken. One the filter accepts that the menu never showed would
        be access handed out for guessing a uuid — which is the whole of the
        filter's power to widen, and why it has none.
        """
        mine, theirs = await scoped.scope(name="Mine"), await scoped.scope(name="Theirs")
        seen = await scoped.screened("Yarrowia lipid factories")
        unseen = await scoped.screened("Something else entirely")
        await scoped.found(await scoped.run(mine), seen)
        await scoped.found(await scoped.run(theirs, query="q-other"), unseen)
        await _grant(scoped, role=Role.RESEARCHER, scope_id=mine.scope_id)

        async with scoped.harness.context.uow_factory() as uow:
            offered = await reachable_collections(
                uow, scoped.harness.context, await _actor(scoped, Role.RESEARCHER)
            )
        assert [version.scope_id for version in offered] == [mine.scope_id]

        # Every entry on the menu answers…
        assert await self._visible(scoped, Role.RESEARCHER, mine.scope_id) == {seen}
        # …and what it left out is refused rather than quietly answered.
        with pytest.raises(NotFound):
            await self._visible(scoped, Role.RESEARCHER, theirs.scope_id)

    async def test_an_id_that_names_no_collection_is_refused_the_same_way(
        self, scoped: DeletionLab
    ) -> None:
        """One answer for "not yours" and "not here", so neither tells you which."""
        async with scoped.harness.context.uow_factory() as uow:
            with pytest.raises(NotFound):
                await collection_work_ids(
                    uow,
                    scoped.harness.context,
                    await _actor(scoped, Role.ADMIN),
                    scoped.harness.context.new_id(),
                )


class TestWhatAReleaseWasDrawnFrom:
    """Which collections a release records, so its row can name them.

    Every release here is called ``corpus``, so without this a row reads
    ``corpus@2026.12.17`` and leaves the reader to guess what is in it.
    """

    async def _covering(self, scoped: DeletionLab, role: Role, work_ids: set) -> list[str]:
        async with scoped.harness.context.uow_factory() as uow:
            versions = await collections_covering(
                uow, scoped.harness.context, await _actor(scoped, role), work_ids
            )
        return [version.name for version in versions]

    async def test_it_names_the_collections_whose_papers_went_in(self, scoped: DeletionLab) -> None:
        """And only those.

        A collection that put nothing in is not merely noise on the row. A
        collection a release records is one that release holds, and deleting it
        is then refused (``application/scope_deletion.py``) — so naming one that
        contributed nothing would quietly take away the right to delete it.
        """
        yeasts, bees = await scoped.scope(name="Yeasts"), await scoped.scope(name="Bees")
        lipids = await scoped.screened("Yarrowia lipid factories")
        foraging = await scoped.screened("Honeybee foraging range")
        await scoped.found(await scoped.run(yeasts), lipids)
        await scoped.found(await scoped.run(bees, query="q-bees"), foraging)

        assert await self._covering(scoped, Role.ADMIN, {lipids, foraging}) == ["Bees", "Yeasts"]
        assert await self._covering(scoped, Role.ADMIN, {lipids}) == ["Yeasts"]

    async def test_a_release_of_papers_no_collection_found_names_none(
        self, scoped: DeletionLab
    ) -> None:
        """Uploaded by hand, or left behind when a run was deleted: no canopy."""
        await scoped.scope(name="Yeasts")
        loose = await scoped.screened("Handed over on a memory stick")

        assert await self._covering(scoped, Role.ADMIN, {loose}) == []
        assert await self._covering(scoped, Role.ADMIN, set()) == []

    async def test_it_names_no_collection_the_drafter_could_not_reach(
        self, scoped: DeletionLab
    ) -> None:
        """The record never says more than the person assembling it could see."""
        mine, theirs = await scoped.scope(name="Mine"), await scoped.scope(name="Theirs")
        seen = await scoped.screened("Yarrowia lipid factories")
        unseen = await scoped.screened("Something else entirely")
        await scoped.found(await scoped.run(mine), seen)
        await scoped.found(await scoped.run(theirs, query="q-other"), unseen)
        await _grant(scoped, role=Role.RESEARCHER, scope_id=mine.scope_id)

        assert await self._covering(scoped, Role.ADMIN, {seen, unseen}) == ["Mine", "Theirs"]
        assert await self._covering(scoped, Role.RESEARCHER, {seen, unseen}) == ["Mine"]


class TestNamingAReleaseThatRecordedNothing:
    """A release older than the recording, named from the papers it holds.

    It cannot be given what it never recorded: it is published, and a published
    release is immutable — a correction is a successor release. So the page works
    its collections out instead, by the same rule a draft records them with.
    """

    async def _behind(self, scoped: DeletionLab, role: Role) -> dict:
        async with scoped.harness.context.uow_factory() as uow:
            return await collections_behind_releases(
                uow, scoped.harness.context, await _actor(scoped, role)
            )

    async def test_it_names_the_collections_whose_papers_that_release_holds(
        self, scoped: DeletionLab
    ) -> None:
        yeasts, bees = await scoped.scope(name="Yeasts"), await scoped.scope(name="Bees")
        lipids = await scoped.screened("Yarrowia lipid factories")
        foraging = await scoped.screened("Honeybee foraging range")
        await scoped.found(await scoped.run(yeasts), lipids)
        await scoped.found(await scoped.run(bees, query="q-bees"), foraging)
        of_yeasts = await scoped.release(lipids, ReleaseState.PUBLISHED)
        of_bees = await scoped.release(foraging, ReleaseState.PUBLISHED, semantic_version="1.1.0")

        behind = await self._behind(scoped, Role.ADMIN)
        assert [version.name for version in behind[of_yeasts.id]] == ["Yeasts"]
        assert [version.name for version in behind[of_bees.id]] == ["Bees"]

    async def test_a_release_of_papers_no_collection_found_is_named_by_none(
        self, scoped: DeletionLab
    ) -> None:
        """Silence stays silence: working one out is a fallback, not a guess."""
        await scoped.scope(name="Yeasts")
        loose = await scoped.screened("Handed over on a memory stick")
        release = await scoped.release(loose, ReleaseState.PUBLISHED)

        assert (await self._behind(scoped, Role.ADMIN)).get(release.id) is None

    async def test_a_name_a_grant_withholds_does_not_return_through_a_release(
        self, scoped: DeletionLab
    ) -> None:
        """The way in that the fallback opens, and does not.

        Releases are listed to every member while collections are not, so a
        release naming whatever its papers belong to would hand out the names
        that holding back ``/scopes`` exists to keep. The paper stays in the
        release either way; what the reader may be told is its collection's name.
        """
        mine, theirs = await scoped.scope(name="Mine"), await scoped.scope(name="Theirs")
        seen = await scoped.screened("Yarrowia lipid factories")
        unseen = await scoped.screened("Something else entirely")
        await scoped.found(await scoped.run(mine), seen)
        await scoped.found(await scoped.run(theirs, query="q-other"), unseen)
        await _grant(scoped, role=Role.RESEARCHER, scope_id=mine.scope_id)
        ours = await scoped.release(seen, ReleaseState.PUBLISHED)
        hidden = await scoped.release(unseen, ReleaseState.PUBLISHED, semantic_version="1.1.0")

        admin = await self._behind(scoped, Role.ADMIN)
        assert [version.name for version in admin[ours.id]] == ["Mine"]
        assert [version.name for version in admin[hidden.id]] == ["Theirs"]

        researcher = await self._behind(scoped, Role.RESEARCHER)
        assert [version.name for version in researcher[ours.id]] == ["Mine"]
        assert researcher.get(hidden.id) is None
