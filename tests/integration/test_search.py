"""Search: Ask's retrieval without the model, and a result opened in its paper.

Uses the two-workspace deployment of `test_evaluation_service`: a public paper
and a restricted one, a steward who sees both and an outsider who must not.
"""

# ruff: noqa: F811  -- `stack` is the fixture shared from test_evaluation_service.
from __future__ import annotations

import pytest

from lab_assistant.application.retrieval import RetrievalService
from lab_assistant.contracts.errors import NotFound
from tests.integration.test_evaluation_service import _run, stack  # noqa: F401

PUBLIC = "Lipid production in an oleaginous yeast"
RESTRICTED = "Confidential strain screen"


def _retrieval(stack) -> RetrievalService:
    return RetrievalService(stack["harness"].context)


class TestFindingPassages:
    async def test_each_result_says_how_it_was_found(self, stack) -> None:
        result = await _retrieval(stack).retrieve(
            stack["steward"], query="lipid yield glycerol", top_k=10, phrases=True
        )
        assert result.evidence
        keys = [result.handle_index[block.handle]["chunk_key"] for block in result.evidence]
        assert set(result.found_by) == set(keys)
        for how in result.found_by.values():
            assert how and set(how) <= {"words", "meaning"}

    async def test_words_only_keeps_to_passages_holding_the_words(self, stack) -> None:
        result = await _retrieval(stack).retrieve(
            stack["steward"], query="glycerol", top_k=10, phrases=True, match="words"
        )
        assert result.evidence
        assert all(how == ("words",) for how in result.found_by.values())
        assert all("glycerol" in block.text.lower() for block in result.evidence)

    async def test_a_quoted_phrase_must_appear_as_written(self, stack) -> None:
        retrieval = _retrieval(stack)
        found = await retrieval.retrieve(
            stack["steward"], query='"lipid yield"', top_k=10, phrases=True, match="words"
        )
        assert found.evidence
        assert all("lipid yield" in " ".join(b.text.lower().split()) for b in found.evidence)
        # The same words, not in that order: no passage says "yield lipid".
        none = await retrieval.retrieve(
            stack["steward"], query='"yield lipid"', top_k=10, phrases=True, match="words"
        )
        assert none.evidence == []

    async def test_a_restricted_paper_stays_out_of_an_outsiders_results(self, stack) -> None:
        outsider = stack["deployment"].outsider_actor
        result = await _retrieval(stack).retrieve(
            outsider, query="strain lipid yield", top_k=10, phrases=True
        )
        assert RESTRICTED not in {block.work_title for block in result.evidence}


class TestOpeningAPassage:
    async def _key(self, stack, actor, title: str) -> str:
        result = await _retrieval(stack).retrieve(actor, query="strain lipid yield", top_k=10)
        block = next(b for b in result.evidence if b.work_title == title)
        return result.handle_index[block.handle]["chunk_key"]

    async def test_a_result_opens_in_its_paper(self, stack) -> None:
        steward = stack["steward"]
        key = await self._key(stack, steward, PUBLIC)
        opened = await _retrieval(stack).open_passage(steward, chunk_key=key)
        assert opened["resolved"], opened
        assert opened["nodes"] and opened["nodes"][0]["text"]
        assert opened["place"]["kind"]
        assert opened["release_label"]

    async def test_an_outsider_cannot_open_a_restricted_passage(self, stack) -> None:
        key = await self._key(stack, stack["steward"], RESTRICTED)
        with pytest.raises(NotFound):
            await _retrieval(stack).open_passage(stack["deployment"].outsider_actor, chunk_key=key)

    async def test_an_unknown_passage_is_not_found(self, stack) -> None:
        with pytest.raises(NotFound):
            await _retrieval(stack).open_passage(stack["steward"], chunk_key="no-such-passage")


class TestThresholdMetrics:
    """A threshold names what a run measures, at any depth, or it fails visibly."""

    def _benchmark(self, stack, thresholds):
        return {
            "benchmark_id": "depths",
            "version": "1.0.0",
            "kind": "retrieval",
            "description": "thresholds at several depths",
            "origin": "test",
            "licence": "internal",
            "permitted_use": "testing",
            "sensitivity": "internal",
            "cases": [
                {
                    "case_id": "yield",
                    "question": "What lipid yield was reported for the engineered strain?",
                    "relevant": [str(stack["yeast_id"])],
                }
            ],
            "thresholds": thresholds,
        }

    async def test_recall_is_measured_at_the_depth_a_threshold_names(self, stack) -> None:
        run = await _run(stack, self._benchmark(stack, {"recall@3": 0.5, "ndcg@3": 0.1}))
        assert "recall@3" in run["metrics"] and "ndcg@3" in run["metrics"]
        k = stack["harness"].context.settings.retrieval_final_top_k
        assert f"recall@{k}" in run["metrics"]
        assert run["gates"]["retrieval:recall@3"] is True

    async def test_a_threshold_naming_nothing_measured_fails_and_says_so(self, stack) -> None:
        run = await _run(stack, self._benchmark(stack, {"precision": 0.5}))
        assert run["gates"]["retrieval:precision"] is False
        assert run["passed"] is False
        assert any(
            "precision is not something a retrieval run measures" in f for f in run["failures"]
        )
