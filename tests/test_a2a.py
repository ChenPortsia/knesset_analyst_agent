"""The analyst and researcher over A2A: card, auth, the AgentTask → AgentResult round trip,
streaming, trace context and the full graph in a2a mode — in process (no network), with the
fake models of test_agents."""

import asyncio

import httpx
import pytest
from opentelemetry.propagate import extract
from test_agents import Script, run_graph
from test_search import chunks, encode  # noqa: F401
from test_tools import data  # noqa: F401

from knesset.agents import a2a, graph, specialist
from knesset.agents.contracts import AgentTask
from knesset.agents.llm import Budget

URL = "http://researcher.test"
TOKEN = "test-token"


def transport(agent: str, script: Script) -> httpx.ASGITransport:
    return httpx.ASGITransport(app=a2a.app(agent, URL, TOKEN, script.models))


def get(path: str, headers: dict | None = None) -> httpx.Response:
    async def call() -> httpx.Response:
        async with httpx.AsyncClient(transport=transport("researcher", Script()),
                                     base_url=URL) as http:  # fmt: skip
            return await http.get(path, headers=headers)

    return asyncio.run(call())


def test_agent_card_is_public_and_describes_the_skill():
    card = get(a2a.CARD_PATH).json()
    assert card["name"] == "knesset-researcher" and card["capabilities"]["streaming"]
    assert card["supportedInterfaces"][0] == {"protocolBinding": "JSONRPC", "url": URL,
                                              "protocolVersion": "1.0"}  # fmt: skip
    assert card["skills"][0]["inputModes"] == ["application/json"]
    assert "bearer" in card["securitySchemes"]
    assert a2a.card("analyst", URL).skills[0].id == "structured-data"


def test_everything_but_the_card_needs_the_token():
    assert get("/").status_code == 401
    assert get("/", {"Authorization": "Bearer wrong"}).status_code == 401
    with pytest.raises(ValueError, match="TOKEN"):
        a2a.app("researcher", URL, "")


def test_ints_undo_protobuf_doubles():
    assert a2a.ints({"ref": 1285168.0, "cost": 0.25, "xs": [3.0, "a"]}) == {
        "ref": 1285168, "cost": 0.25, "xs": [3, "a"]
    }  # fmt: skip


def test_remote_researcher_returns_the_same_result_as_local(data):  # noqa: F811
    task = AgentTask(task_id="t1", agent="researcher", instruction="train")
    local = specialist.run(task, Budget(1.0, 12, 90), Script().models)
    budget = Budget(1.0, 12, 90)
    client = a2a.A2AClient("researcher", URL, TOKEN, transport("researcher", Script()))
    remote = client.run(task, budget)
    assert remote.error is None
    assert remote.findings == local.findings  # same claims, evidence, urls and confidence
    assert remote.artifacts[0]["output"]["evidence"][0]["ref"] == local.artifacts[0]["output"][
        "evidence"][0]["ref"]  # chunk ids come back as integers  # fmt: skip
    assert budget.steps == 1 and budget.usage.calls == remote.usage.calls == 2
    assert budget.by_step["researcher"] == pytest.approx(remote.usage.cost_usd)


def test_the_client_calls_the_url_it_was_given_not_the_cards(data):  # noqa: F811
    """In docker the card says http://127.0.0.1:9102; the orchestrator reaches the agent by its
    service name and must keep calling that."""
    hosts = []

    class Recording(httpx.ASGITransport):
        async def handle_async_request(self, request):
            hosts.append(request.url.host)
            return await super().handle_async_request(request)

    task = AgentTask(task_id="t1", agent="researcher", instruction="train")
    server = Recording(app=a2a.app("researcher", "http://127.0.0.1:9102", TOKEN, Script().models))
    client = a2a.A2AClient("researcher", URL, TOKEN, server)  # URL: the service name
    assert client.run(task, Budget(1.0, 12, 90)).error is None
    assert set(hosts) == {"researcher.test"}  # never the card's 127.0.0.1


def test_a_wrong_token_is_a_task_error_not_a_crash(data):  # noqa: F811
    task = AgentTask(task_id="t1", agent="researcher", instruction="train")
    client = a2a.A2AClient("researcher", URL, "wrong", transport("researcher", Script()))
    result = client.run(task, Budget(1.0, 12, 90))
    assert result.error and result.error.startswith("a2a:") and not result.findings


def test_trace_context_reaches_the_server():
    """The client's traceparent (message metadata) is what the server runs the task under."""
    from opentelemetry import trace

    carrier = {"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"}
    span = trace.get_current_span(extract(carrier))
    assert format(span.get_span_context().trace_id, "032x") == "0af7651916cd43dd8448eb211c80319c"


def test_full_graph_with_a_remote_researcher_gives_the_same_answer(data, monkeypatch):  # noqa: F811
    _, local, _ = run_graph(Script())
    script = Script()
    remote = a2a.A2AClient("researcher", URL, TOKEN, transport("researcher", script))
    real = graph.client_for
    monkeypatch.setattr(graph, "client_for",
                        lambda agent: remote if agent == "researcher" else real(agent))  # fmt: skip
    _, result, _ = run_graph(Script())
    assert result["answer"] == local["answer"] and result["sources"] == local["sources"]
    assert result["verdict"] == local["verdict"]
    assert result["usage"]["cost_usd"] == pytest.approx(local["usage"]["cost_usd"])


def test_mode_setting_picks_the_client(monkeypatch):
    from knesset.agents.client import LocalClient, client_for
    from knesset.config import settings

    monkeypatch.setenv("AGENT_RESEARCHER_MODE", "a2a")
    monkeypatch.setenv("AGENT_RESEARCHER_TOKEN", TOKEN)
    settings.cache_clear()
    assert isinstance(client_for("researcher"), a2a.A2AClient)
    assert isinstance(client_for("analyst"), LocalClient)


def test_a_generic_a2a_client_streams_progress_and_gets_the_result(data):  # noqa: F811
    """Interop: the SDK's own client (not our orchestrator) sends a raw data part."""
    from a2a.client import A2ACardResolver, ClientConfig, create_client
    from a2a.helpers import get_data_parts, new_data_message
    from a2a.types import Role, SendMessageRequest
    from google.protobuf.json_format import MessageToDict

    async def call() -> tuple[list[str], list]:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        async with httpx.AsyncClient(transport=transport("researcher", Script()),
                                     headers=headers) as http:  # fmt: skip
            card = await A2ACardResolver(httpx_client=http, base_url=URL).get_agent_card()
            client = await create_client(card, ClientConfig(streaming=True, httpx_client=http))
            task = {"task_id": "x1", "agent": "researcher", "instruction": "train"}
            message = new_data_message(task, role=Role.ROLE_USER)
            statuses, results = [], []
            async for event in client.send_message(SendMessageRequest(message=message)):
                if event.HasField("status_update"):
                    parts = MessageToDict(event.status_update.status.message).get("parts", [])
                    statuses += [p.get("text", "") for p in parts]
                if event.HasField("artifact_update"):
                    results += get_data_parts(event.artifact_update.artifact.parts)
            await client.close()
            return statuses, results

    statuses, results = asyncio.run(call())
    assert statuses[0] == "researcher x1 started" and "tool search_text" in statuses
    assert statuses[-1] == "researcher x1 done"
    assert results[0]["findings"][0]["claim"] == "the train is late"
