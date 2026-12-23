"""Automated golden-dataset evaluation test harness using ADK AgentEvaluator."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from support_desk_agent.eval.run_vertex_eval import load_golden_rows

EVAL_DIR = Path(__file__).resolve().parent.parent / "support_desk_agent" / "eval"


def test_golden_eval_rows_load_cleanly() -> None:
    """Verify the golden EvalSet converts cleanly for both ADK and Vertex AI EvalTask."""
    rows = load_golden_rows(EVAL_DIR / "support_desk.evalset.json")
    assert len(rows) == 5
    for row in rows:
        assert row["eval_id"]
        assert row["prompt"]
        assert row["reference"]


@pytest.mark.live_eval
@pytest.mark.asyncio
async def test_adk_agent_evaluator_regression_suite() -> None:
    """Run ADK AgentEvaluator against golden trajectories and test_config.json thresholds."""
    if not (os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GEMINI_API_KEY")):
        pytest.skip("Set GOOGLE_CLOUD_PROJECT (Vertex AI ADC) or GEMINI_API_KEY to run live evals.")

    from google.adk.evaluation.agent_evaluator import AgentEvaluator

    await AgentEvaluator.evaluate(
        agent_module="support_desk_agent",
        eval_dataset_file_path_or_dir=str(EVAL_DIR / "support_desk.test.json"),
        num_runs=1,
        print_detailed_results=True,
    )
