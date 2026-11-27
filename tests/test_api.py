from __future__ import annotations

import asyncio
import json

import pytest

API = "/api/v1"


async def _poll(client, path, done, timeout=30.0, interval=0.2):
    deadline = asyncio.get_running_loop().time() + timeout
    payload = None
    while asyncio.get_running_loop().time() < deadline:
        response = await client.get(f"{API}{path}")
        assert response.status_code == 200, response.text
        payload = response.json()
        if done(payload):
            return payload
        await asyncio.sleep(interval)
    raise AssertionError(f"timed out polling {path}: {payload}")


def _workflow_spec() -> dict:
    return {
        "description": "RAG + LLM answer",
        "variables": {"audience": "engineer"},
        "nodes": [
            {"id": "start", "type": "start"},
            {
                "id": "rag",
                "type": "rag",
                "config": {"query": "{{ input.question }}", "top_k": 3},
            },
            {
                "id": "llm",
                "type": "llm",
                "config": {
                    "system": "你是一个严谨的知识库助手。",
                    "prompt": "资料：\n{{ nodes.rag.context }}\n\n问题：{{ input.question }}",
                    "model": {"provider": "mock", "temperature": 0.1},
                    "mock_response": "演示回答：平台包含提示词、RAG、工具、编排、Trace 与评测。",
                },
            },
            {"id": "end", "type": "end"},
        ],
        "edges": [
            {"source": "start", "target": "rag"},
            {"source": "rag", "target": "llm"},
            {"source": "llm", "target": "end"},
        ],
    }


def _approval_spec() -> dict:
    return {
        "nodes": [
            {"id": "start", "type": "start"},
            {
                "id": "gate",
                "type": "approval",
                "config": {"title": "Release gate", "description": "Approve?"},
            },
            {"id": "yes", "type": "template", "config": {"template": "approved: {{ input.question }}"}},
            {"id": "no", "type": "template", "config": {"template": "rejected"}},
            {"id": "end", "type": "end"},
        ],
        "edges": [
            {"source": "start", "target": "gate"},
            {"source": "gate", "target": "yes", "when": {"route": "approved"}},
            {"source": "gate", "target": "no", "when": {"route": "rejected"}},
            {"source": "yes", "target": "end"},
            {"source": "no", "target": "end"},
        ],
    }


async def test_health_and_meta(client):
    health = await client.get(f"{API}/health")
    assert health.status_code == 200
    body = health.json()
    assert body["database"]["ok"] is True
    assert body["llm"]["default_provider"] == "mock"
    stats = await client.get(f"{API}/stats")
    assert stats.status_code == 200
    assert "counts" in stats.json()


async def test_prompt_knowledge_tools_and_workflow_flow(client):
    prompt = await client.post(
        f"{API}/prompts",
        json={
            "name": "support-answer",
            "description": "answer with context",
            "template": "Context: {{ context }}\nQuestion: {{ question }}",
            "labels": ["production"],
        },
    )
    assert prompt.status_code == 201, prompt.text
    prompt_id = prompt.json()["id"]
    assert prompt.json()["versions"][0]["variables"] == ["context", "question"]

    version = await client.post(
        f"{API}/prompts/{prompt_id}/versions",
        json={"template": "Q: {{ question }}\nC: {{ context }}\nBe concise.", "changelog": "tighten"},
    )
    assert version.status_code == 201, version.text
    assert version.json()["version"] == 2

    render = await client.post(
        f"{API}/prompts/{prompt_id}/render",
        json={"variables": {"question": "what?", "context": "docs"}, "version": 1},
    )
    assert render.status_code == 200
    assert "Question: what?" in render.json()["text"]

    diff = await client.get(f"{API}/prompts/{prompt_id}/diff?base=1&target=2")
    assert diff.status_code == 200
    assert "-Context:" in diff.json()["template_diff"]

    activated = await client.post(f"{API}/prompts/{prompt_id}/versions/2/activate")
    assert activated.status_code == 200
    detail = await client.get(f"{API}/prompts/{prompt_id}")
    assert detail.json()["active_version_id"] == activated.json()["id"]
    versions = {item["version"]: item for item in detail.json()["versions"]}
    assert "production" in versions[2]["labels"]
    assert "production" not in versions[1]["labels"]

    document = await client.post(
        f"{API}/documents",
        json={
            "title": "Platform overview",
            "content": (
                "# AI application foundation\n\n"
                "The platform provides prompt management, a RAG pipeline, a tool registry, "
                "workflow orchestration, trace records and evaluation.\n\n"
                "It supports conditional routing, parallel branches, human approval and run analysis."
            ),
        },
    )
    assert document.status_code == 201, document.text
    duplicate = await client.post(
        f"{API}/documents",
        json={"title": "Platform overview", "content": document.text and (
            "# AI application foundation\n\nThe platform provides prompt management, a RAG pipeline, a tool registry, "
            "workflow orchestration, trace records and evaluation.\n\n"
            "It supports conditional routing, parallel branches, human approval and run analysis."
        )},
    )
    assert duplicate.status_code == 200

    search = await client.post(
        f"{API}/rag/search", json={"query": "workflow orchestration and trace", "top_k": 3}
    )
    assert search.status_code == 200, search.text
    assert search.json()["hits"], search.text

    tools = await client.get(f"{API}/tools")
    names = {tool["name"] for tool in tools.json()}
    assert {"calculator", "current_time"} <= names

    invoked = await client.post(
        f"{API}/tools/calculator/invoke", json={"arguments": {"expression": "(3+4)*2"}}
    )
    assert invoked.status_code == 200, invoked.text
    assert invoked.json()["result"]["result"] == 14

    bad_tool = await client.post(
        f"{API}/tools/calculator/invoke", json={"arguments": {"expression": 123}}
    )
    assert bad_tool.status_code == 422
    assert bad_tool.json()["error"]["code"] == "validation_error"

    invalid_workflow = await client.post(
        f"{API}/workflows",
        json={
            "name": "bad-flow",
            "spec": {"nodes": [{"id": "boom", "type": "template"}], "edges": []},
        },
    )
    assert invalid_workflow.status_code == 422, invalid_workflow.text

    workflow = await client.post(
        f"{API}/workflows",
        json={"name": "rag-answer", "description": "demo", "spec": _workflow_spec()},
    )
    assert workflow.status_code == 201, workflow.text
    workflow_id = workflow.json()["id"]

    validation = await client.post(f"{API}/workflows/validate", json={"spec": _workflow_spec()})
    assert validation.status_code == 200
    assert validation.json()["valid"] is True

    run_payload = {
        "workflow_id": workflow_id,
        "input": {"question": "What does the platform provide?"},
        "session_id": "session-1",
    }
    run = await client.post(
        f"{API}/runs", json=run_payload, headers={"Idempotency-Key": "demo-idem-key"}
    )
    assert run.status_code == 202, run.text
    run_id = run.json()["id"]
    duplicate = await client.post(
        f"{API}/runs", json=run_payload, headers={"Idempotency-Key": "demo-idem-key"}
    )
    assert duplicate.json()["id"] == run_id
    finished = await _poll(
        client, f"/runs/{run_id}", lambda payload: payload["status"] in {"succeeded", "failed"}
    )
    assert finished["status"] == "succeeded", finished
    assert "演示回答" in finished["output"]["answer"]
    assert len(finished["steps"]) >= 4
    assert finished["analysis"]["step_count"] >= 4
    assert finished["tokens_out"] > 0

    trace = await client.get(f"{API}/runs/{run_id}/trace")
    assert trace.status_code == 200
    assert len(trace.json()["spans"]) >= 4
    assert trace.json()["analysis"]["retry_count"] == 0

    async with client.stream("GET", f"{API}/runs/{run_id}/events") as response:
        assert response.status_code == 200
        body = "".join([chunk async for chunk in response.aiter_text()])
    assert "run.snapshot" in body
    assert "run.succeeded" in body
    assert "stream.end" in body

    session = await client.get(f"{API}/sessions/session-1")
    assert session.status_code == 200
    assert len(session.json()["messages"]) == 2

    approval_workflow = await client.post(
        f"{API}/workflows",
        json={"name": "approval-flow", "spec": _approval_spec()},
    )
    assert approval_workflow.status_code == 201, approval_workflow.text
    approval_run = await client.post(
        f"{API}/runs",
        json={"workflow_id": approval_workflow.json()["id"], "input": {"question": "ship it?"}},
    )
    approval_run_id = approval_run.json()["id"]
    waiting = await _poll(
        client,
        f"/runs/{approval_run_id}",
        lambda payload: payload["status"] == "waiting_approval",
    )
    assert waiting["pending"]["type"] == "approval"
    assert waiting["pending"]["node_id"] == "gate"

    resumed = await client.post(
        f"{API}/runs/{approval_run_id}/resume",
        json={"approved": True, "note": "LGTM"},
    )
    assert resumed.status_code == 202, resumed.text
    approved = await _poll(
        client,
        f"/runs/{approval_run_id}",
        lambda payload: payload["status"] in {"succeeded", "failed"},
    )
    assert approved["status"] == "succeeded", approved
    assert approved["output"]["answer"] == "approved: ship it?"


async def test_evaluation_flow(client):
    dataset = await client.post(
        f"{API}/evals/datasets", json={"name": "smoke-eval", "description": "two cases"}
    )
    assert dataset.status_code == 201, dataset.text
    dataset_id = dataset.json()["id"]
    cases = await client.post(
        f"{API}/evals/datasets/{dataset_id}/cases",
        json={
            "cases": [
                {"case_key": "q1", "input": {"question": "what is included?"}, "expected": {"answer": "演示回答"}},
                {"case_key": "q2", "input": {"question": "which modules?"}, "expected": {"answer": "演示回答"}},
            ]
        },
    )
    assert cases.status_code == 201, cases.text

    workflow = await client.post(
        f"{API}/workflows",
        json={"name": "eval-workflow", "spec": _workflow_spec()},
    )
    assert workflow.status_code == 201, workflow.text
    workflow_id = workflow.json()["id"]

    eval_run = await client.post(
        f"{API}/evals/runs",
        json={
            "dataset_id": dataset_id,
            "workflow_id": workflow_id,
            "metrics": [
                {"name": "contains", "threshold": 1.0},
                {"name": "latency", "threshold": 1.0, "max_ms": 60000},
            ],
        },
    )
    assert eval_run.status_code == 202, eval_run.text
    eval_run_id = eval_run.json()["id"]
    finished = await _poll(
        client,
        f"/evals/runs/{eval_run_id}",
        lambda payload: payload["status"] != "running",
        timeout=60,
    )
    assert finished["status"] == "succeeded", finished
    assert finished["metrics"]["overall"]["cases"] == 2
    assert finished["metrics"]["overall"]["pass_rate"] == 1.0
    assert len(finished["results"]) == 2

    second = await client.post(
        f"{API}/evals/runs",
        json={
            "dataset_id": dataset_id,
            "workflow_id": workflow_id,
            "metrics": [{"name": "contains", "threshold": 1.0}],
        },
    )
    second_id = second.json()["id"]
    await _poll(
        client,
        f"/evals/runs/{second_id}",
        lambda payload: payload["status"] != "running",
        timeout=60,
    )
    compare = await client.get(
        f"{API}/evals/compare?base_id={eval_run_id}&candidate_id={second_id}"
    )
    assert compare.status_code == 200, compare.text
    assert compare.json()["ties"] == 2
    assert "overall" in compare.json()["metric_deltas"]


async def test_error_envelope(client):
    response = await client.post(f"{API}/runs", json={"workflow_id": "missing"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    invalid = await client.post(f"{API}/prompts", json={})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "request_validation_error"


async def test_optional_api_key(client):
    from app.core.config import settings

    settings.api_key = "test-secret"
    try:
        health = await client.get(f"{API}/health")
        assert health.status_code == 200
        denied = await client.get(f"{API}/workflows")
        assert denied.status_code == 401
        allowed = await client.get(f"{API}/workflows", headers={"X-API-Key": "test-secret"})
        assert allowed.status_code == 200
    finally:
        settings.api_key = None
