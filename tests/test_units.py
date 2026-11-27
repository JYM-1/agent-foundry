from __future__ import annotations

import pytest

from app.core.errors import ValidationError
from app.schemas.workflow import ConditionSpec, WorkflowSpec
from app.services.llm.pricing import compute_cost
from app.services.llm.base import Usage
from app.services.rag.chunking import chunk_text
from app.services.tools.builtins import calculator, current_time
from app.services.workflow.spec import validate_spec
from app.services.workflow.template import evaluate_condition, render_value, resolve_value


def test_render_value_supports_native_expressions_and_templates():
    context = {
        "input": {"count": 3, "name": "Ada"},
        "vars": {"tone": "concise"},
        "nodes": {"rag": {"context": "grounded"}},
        "last": {},
        "route": None,
        "answer": None,
        "session": {},
    }
    assert resolve_value("{{ input.count }}", context) == 3
    assert render_value("hello {{ input.name }}", context) == "hello Ada"
    assert resolve_value({"n": "{{ input.count }}", "label": "{{ vars.tone }}"}, context) == {
        "n": 3,
        "label": "concise",
    }
    with pytest.raises(ValidationError):
        resolve_value("{{ input.missing }}", context)


def test_evaluate_condition_ops():
    state = {
        "input": {"question": "how many?", "count": 5, "tags": ["a", "b"]},
        "vars": {},
        "node_outputs": {"router": {"route": "rag"}},
        "route": "rag",
        "last_node": "router",
    }
    def check(path, op, value=None):
        return evaluate_condition(state, ConditionSpec(path=path, op=op, value=value))

    assert check("input.count", "gte", 5)
    assert check("input.question", "contains", "many")
    assert check("input.tags", "contains", "a")
    assert check("route", "eq", "rag")
    assert check("nodes.router.route", "eq", "rag")
    assert check("input.missing", "exists") is False
    assert check("input.question", "regex", r"how\s+many")
    assert check("input.tags", "in", ["a", "z"]) is False
    assert check("input.count", "lt", 10)


def test_chunking_produces_ordered_overlapping_chunks():
    text = "\n\n".join(
        f"# Section {index}\n\n" + ("这是一段用于测试切分逻辑的中文内容。" * 30)
        for index in range(4)
    )
    chunks = chunk_text(text, target_chars=300, overlap_chars=50, max_chars=400)
    assert len(chunks) >= 4
    assert [chunk.position for chunk in chunks] == list(range(len(chunks)))
    assert all(chunk.tokens > 0 for chunk in chunks)
    assert any(chunk.meta.get("heading") for chunk in chunks)
    assert all(len(chunk.content) <= 500 for chunk in chunks)


def test_calculator_is_safe():
    assert calculator("(3+4)*2")["result"] == 14
    assert calculator("sqrt(9) + max(1, 2)")["result"] == 5
    with pytest.raises(Exception):
        calculator("__import__('os').system('echo hacked')")
    with pytest.raises(Exception):
        calculator("9 ** 999")


def test_current_time_validates_timezone():
    assert "Asia/Shanghai" in current_time("Asia/Shanghai")["timezone"]
    with pytest.raises(Exception):
        current_time("Mars/Olympus")


def test_pricing():
    cost = compute_cost("claude-sonnet-5", Usage(input_tokens=1_000_000, output_tokens=1_000_000))
    assert cost == pytest.approx(18.0)
    assert compute_cost("mock-echo", Usage(input_tokens=100, output_tokens=100)) == 0.0


def _spec(**overrides):
    base = {
        "nodes": [
            {"id": "start", "type": "start"},
            {"id": "end", "type": "end"},
        ],
        "edges": [{"source": "start", "target": "end"}],
    }
    base.update(overrides)
    return WorkflowSpec.model_validate(base)


def test_valid_spec():
    report = validate_spec(_spec())
    assert report.valid, report.errors


def test_invalid_spec_missing_start():
    spec = WorkflowSpec.model_validate(
        {"entry": "a", "nodes": [{"id": "a", "type": "template"}], "edges": []}
    )
    report = validate_spec(spec)
    assert not report.valid
    assert any("start node" in error for error in report.errors)


def test_unconditional_cycle_rejected():
    spec = WorkflowSpec.model_validate(
        {
            "nodes": [
                {"id": "start", "type": "start"},
                {"id": "a", "type": "template"},
                {"id": "b", "type": "template"},
            ],
            "edges": [
                {"source": "start", "target": "a"},
                {"source": "a", "target": "b"},
                {"source": "b", "target": "a"},
            ],
        }
    )
    report = validate_spec(spec)
    assert not report.valid
    assert any("cycle" in error for error in report.errors)


def test_router_route_warnings():
    spec = WorkflowSpec.model_validate(
        {
            "nodes": [
                {"id": "start", "type": "start"},
                {
                    "id": "router",
                    "type": "router",
                    "config": {"mode": "rules", "default_route": "a", "rules": []},
                },
                {"id": "a", "type": "template", "config": {"template": "a"}},
                {"id": "b", "type": "template", "config": {"template": "b"}},
            ],
            "edges": [
                {"source": "start", "target": "router"},
                {"source": "router", "target": "a", "when": {"route": "a"}},
                {"source": "router", "target": "b", "when": {"route": "b"}},
            ],
        }
    )
    report = validate_spec(spec)
    assert report.valid
    codes = {warning.code for warning in report.warnings}
    assert "unmatched_route" in codes
