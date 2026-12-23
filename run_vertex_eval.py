"""Run golden dataset evaluation via Vertex AI GenAI Evaluation Service (EvalTask)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from support_desk_agent.config import get_settings
from support_desk_agent.observability import get_logger

DEFAULT_GOLDEN_PATH = Path(__file__).parent / "support_desk.evalset.json"


def load_golden_rows(evalset_path: Path = DEFAULT_GOLDEN_PATH) -> list[dict[str, str]]:
    """Convert the ADK golden EvalSet JSON into prompt/reference rows for Vertex AI EvalTask."""
    data = json.loads(evalset_path.read_text(encoding="utf-8"))
    rows: list[dict[str, str]] = []
    for case in data.get("eval_cases", []):
        for turn in case.get("conversation", []):
            user_parts = turn.get("user_content", {}).get("parts", [])
            ref_parts = turn.get("final_response", {}).get("parts", [])
            prompt_text = " ".join(p.get("text", "") for p in user_parts).strip()
            reference_text = " ".join(p.get("text", "") for p in ref_parts).strip()
            if prompt_text and reference_text:
                rows.append(
                    {
                        "eval_id": case.get("eval_id", ""),
                        "prompt": prompt_text,
                        "reference": reference_text,
                    }
                )
    return rows


def run_vertex_eval_experiment(
    responses: list[str],
    *,
    evalset_path: Path = DEFAULT_GOLDEN_PATH,
    experiment_name: str = "enterprise-support-desk-golden-eval",
) -> dict[str, Any]:
    """Execute a Vertex AI EvalTask over golden prompts and collected agent responses."""
    import pandas as pd
    import vertexai
    from vertexai.evaluation import EvalTask

    cfg = get_settings()
    logger = get_logger("support_desk.eval")
    rows = load_golden_rows(evalset_path)
    if len(responses) != len(rows):
        raise ValueError(
            f"Expected {len(rows)} responses matching golden dataset, received {len(responses)}."
        )

    vertexai.init(project=cfg.project_id, location=cfg.agent_engine_location)
    dataset = pd.DataFrame(
        [
            {
                "prompt": row["prompt"],
                "reference": row["reference"],
                "response": response,
            }
            for row, response in zip(rows, responses, strict=True)
        ]
    )
    eval_task = EvalTask(
        dataset=dataset,
        metrics=["groundedness", "coherence", "fluency", "safety"],
        experiment=experiment_name,
    )
    result = eval_task.evaluate()
    logger.info(
        "vertex_eval_completed",
        experiment=experiment_name,
        summary_metrics=result.summary_metrics,
    )
    return dict(result.summary_metrics)
