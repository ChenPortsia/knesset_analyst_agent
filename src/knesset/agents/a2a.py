"""The analyst and researcher as A2A servers (official a2a-sdk, A2A spec 1.0, JSON-RPC), and
the A2AClient the orchestrator uses instead of LocalClient when AGENT_<NAME>_MODE=a2a.

- The task travels as a data part holding `AgentTask`; the result comes back as a data
  artifact holding `AgentResult` (PLAN.md §7 contract, unchanged).
- Each agent needs its bearer token (`AGENT_<NAME>_TOKEN`); only the agent card is public.
- The client sends W3C `traceparent` in the message metadata and as a header; the server
  runs the specialist under that context, so a question stays one trace across services.
- Progress streams as status updates: started, each tool call, done.
"""

import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import (
    get_data_parts,
    new_data_message,
    new_data_part,
    new_task_from_user_message,
    new_text_message,
)
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCard, Role, SendMessageRequest, TaskState
from google.protobuf.json_format import MessageToDict, ParseDict
from langchain_core.callbacks import BaseCallbackHandler
from opentelemetry import context as otel_context
from opentelemetry.propagate import extract, inject
from starlette.applications import Starlette
from starlette.responses import JSONResponse

from knesset.agents import specialist
from knesset.agents.contracts import AgentResult, AgentTask
from knesset.agents.llm import Budget
from knesset.agents.models import ModelFactory, chat_model
from knesset.config import settings
from knesset.tracing import tracer

AGENTS = ("analyst", "researcher")
CARD_PATH = "/.well-known/agent-card.json"
SKILLS = {
    "analyst": (
        "structured-data",
        "Knesset structured data",
        "Counts, rankings and trends from the Knesset's structured data (bills, votes, "
        "sessions, queries, people, positions) with governed metrics and read-only SQL. "
        "Every number cites the SQL that produced it.",
        ["How many bills passed in the 25th Knesset?", "How did the factions vote on bill X?"],
    ),
    "researcher": (
        "protocol-search",
        "Knesset protocols",
        "What was said, by whom and where in Knesset committee and plenum protocols (Hebrew): "
        "hybrid search, mention counts, share of words, attendance lists. Every finding cites "
        "its protocol chunks.",
        ["What did MKs say about the cost of living in the Economic Affairs Committee?"],
    ),
}


def card(agent: str, url: str) -> AgentCard:
    """The agent's card: skill, JSON in and out, streaming, bearer auth."""
    sid, name, description, examples = SKILLS[agent]
    return ParseDict(
        {
            "name": f"knesset-{agent}",
            "description": description,
            "version": "1.0.0",
            "supportedInterfaces": [
                {"protocolBinding": "JSONRPC", "url": url, "protocolVersion": "1.0"}
            ],
            "capabilities": {"streaming": True},
            "defaultInputModes": ["application/json"],
            "defaultOutputModes": ["application/json"],
            "securitySchemes": {"bearer": {"httpAuthSecurityScheme": {"scheme": "bearer"}}},
            "securityRequirements": [{"schemes": {"bearer": {}}}],
            "skills": [
                {
                    "id": sid,
                    "name": name,
                    "description": f"{description} Input: an AgentTask JSON object as a data "
                    "part; output: an AgentResult JSON object as a data artifact.",
                    "tags": ["knesset", agent],
                    "examples": examples,
                    "inputModes": ["application/json"],
                    "outputModes": ["application/json"],
                }
            ],
        },
        AgentCard(),
    )


def ints(value: Any) -> Any:
    """Undo protobuf's numbers-as-doubles: 1285168.0 → 1285168 (ids and counts stay integers)."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [ints(v) for v in value]
    if isinstance(value, dict):
        return {k: ints(v) for k, v in value.items()}
    return value


class Progress(BaseCallbackHandler):
    """Streams each tool call of the specialist (running in a worker thread) as a status update."""

    def __init__(self, loop: asyncio.AbstractEventLoop, updater: TaskUpdater):
        self.loop, self.updater = loop, updater

    def on_tool_start(self, serialized: dict, input_str: str, **kwargs: Any) -> None:
        name = (serialized or {}).get("name", "tool")
        status = self.updater.update_status(
            TaskState.TASK_STATE_WORKING, message=new_text_message(f"tool {name}")
        )
        asyncio.run_coroutine_threadsafe(status, self.loop)


class SpecialistExecutor(AgentExecutor):
    """Runs one specialist task per A2A message (the same `specialist.run` as in local mode)."""

    def __init__(self, agent: str, models: ModelFactory = chat_model):
        self.agent, self.models = agent, models

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        current = context.current_task
        if current is None:  # a new task: announce it before any status update
            current = new_task_from_user_message(context.message)
            await event_queue.enqueue_event(current)
        updater = TaskUpdater(event_queue, current.id, current.context_id)
        data = get_data_parts(context.message.parts)
        if not data:
            await updater.failed(new_text_message("send an AgentTask as a JSON data part"))
            return
        task = AgentTask.model_validate(ints(data[0])).model_copy(update={"agent": self.agent})
        await updater.start_work(new_text_message(f"{self.agent} {task.task_id} started"))
        print(f"task   {task.task_id}: {task.instruction[:90]}", flush=True)
        parent = extract(MessageToDict(context.message.metadata))  # the caller's traceparent
        s = settings()
        budget = Budget(task.max_cost_usd or s.agent_max_cost_usd, 1, s.agent_timeout_s)
        progress = Progress(asyncio.get_running_loop(), updater)

        def work() -> AgentResult:
            token = otel_context.attach(parent)
            try:
                return specialist.run(task, budget, self.models, callbacks=[progress])
            finally:
                otel_context.detach(token)

        result = await asyncio.to_thread(work)
        part = new_data_part(result.model_dump(mode="json"), media_type="application/json")
        await updater.add_artifact([part], name="AgentResult")
        await updater.complete(new_text_message(f"{self.agent} {task.task_id} done"))
        status = result.error or f"{len(result.findings)} findings"
        print(f"done   {task.task_id}: {status}, ${result.usage.cost_usd:.4f}", flush=True)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("cancel is not supported")


def bearer(app: Any, token: str) -> Any:
    """ASGI guard: every route but the agent card needs `Authorization: Bearer <token>`."""
    expected = f"Bearer {token}".encode()

    async def guarded(scope: dict, receive: Any, send: Any) -> None:
        guarded_route = scope["type"] == "http" and scope["path"] != CARD_PATH
        if guarded_route and dict(scope["headers"]).get(b"authorization") != expected:
            response = JSONResponse({"error": "missing or wrong bearer token"}, 401)
            await response(scope, receive, send)
            return
        await app(scope, receive, send)

    return guarded


def app(agent: str, url: str, token: str, models: ModelFactory = chat_model) -> Any:
    """The agent's A2A server as an ASGI app: agent card at the well-known path, JSON-RPC at /."""
    if agent not in AGENTS:
        raise ValueError(f"agent must be one of {AGENTS}")
    if not token:
        raise ValueError(f"set AGENT_{agent.upper()}_TOKEN: the A2A server needs a bearer token")
    agent_card = card(agent, url)
    handler = DefaultRequestHandler(
        agent_executor=SpecialistExecutor(agent, models),
        task_store=InMemoryTaskStore(),
        agent_card=agent_card,
    )
    routes = create_agent_card_routes(agent_card) + create_jsonrpc_routes(handler, "/")
    return bearer(Starlette(routes=routes), token)


def run_sync(make: Any) -> Any:
    """Run a coroutine from sync code, also where a loop is already running (notebooks), with
    the caller's context (the OpenTelemetry span) carried over."""
    ctx = contextvars.copy_context()
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(ctx.run, lambda: asyncio.run(make())).result()


class A2AClient:
    """`AgentClient` over A2A: same `run(task, budget)` as LocalClient, the work happens on the
    agent's server. Its cost is charged to the question's budget when the result arrives."""

    def __init__(self, agent: str, url: str, token: str, transport: Any = None):
        self.agent, self.url, self.token, self.transport = agent, url, token, transport

    def run(
        self, task: AgentTask, budget: Budget, models: ModelFactory = chat_model
    ) -> AgentResult:
        budget.step(f"{task.agent} {task.task_id} (a2a)")
        task = task.model_copy(update={"max_cost_usd": budget.left_usd})
        with tracer().start_as_current_span(f"a2a.{task.agent}") as span:
            span.set_attribute("a2a.url", self.url)
            try:
                result = run_sync(lambda: self.send(task))
            except Exception as e:  # noqa: BLE001 — a remote failure is the task's error
                result = AgentResult(task_id=task.task_id, agent=task.agent,
                                     error=f"a2a: {type(e).__name__}: {e}"[:300])  # fmt: skip
        budget.charge(result.usage, task.agent)
        return result

    async def send(self, task: AgentTask) -> AgentResult:
        trace: dict[str, str] = {}
        inject(trace)  # traceparent of the current span
        headers = {"Authorization": f"Bearer {self.token}", **trace}
        timeout = settings().agent_timeout_s + 30
        async with httpx.AsyncClient(headers=headers, timeout=timeout,
                                     transport=self.transport) as http:  # fmt: skip
            agent_card = await A2ACardResolver(
                httpx_client=http, base_url=self.url
            ).get_agent_card()
            # call the address we reached the card at: the card's own (its --public-url) may
            # be the host's 127.0.0.1, which another container cannot reach
            for interface in agent_card.supported_interfaces:
                interface.url = self.url
            client = await create_client(
                agent_card, ClientConfig(streaming=True, httpx_client=http)
            )
            message = new_data_message(
                task.model_dump(mode="json"), media_type="application/json", role=Role.ROLE_USER
            )
            message.metadata.update(trace)
            found, failed = None, ""
            async for event in client.send_message(SendMessageRequest(message=message)):
                artifacts = []
                if event.HasField("artifact_update"):
                    artifacts = [event.artifact_update.artifact]
                elif event.HasField("task"):
                    artifacts = list(event.task.artifacts)
                for artifact in artifacts:
                    if data := get_data_parts(artifact.parts):
                        found = data[0]
                if event.HasField("status_update"):
                    status = event.status_update.status
                    if status.state == TaskState.TASK_STATE_FAILED:
                        failed = MessageToDict(status.message).get("parts", [{}])[0].get("text", "")
            await client.close()
        if found is None:
            raise RuntimeError(failed or "no AgentResult artifact in the response")
        return AgentResult.model_validate(ints(found))


def client(agent: str) -> A2AClient:
    s = settings()
    return A2AClient(agent, getattr(s, f"agent_{agent}_url"), getattr(s, f"agent_{agent}_token"))


__all__ = ["A2AClient", "SpecialistExecutor", "app", "card", "client"]
