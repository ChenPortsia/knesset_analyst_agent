"""The specialists (PLAN.md §7) as LangGraph subgraphs built with `create_agent`: each has its
own prompt, tools and model, a native structured final answer (findings, or the verifier's
verdict) and a cap on model calls, behind `run(AgentTask) -> AgentResult`. Findings may cite
only evidence the agent's own tool calls returned in this task; anything else is dropped."""

import json
import re
from pathlib import Path
from typing import Any, Literal

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware
from langchain.agents.structured_output import ProviderStrategy, StructuredOutputError
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel, Field

from knesset.agents.contracts import AgentResult, AgentTask, Evidence, Finding, Usage
from knesset.agents.llm import Budget, LimitReached
from knesset.agents.models import (
    BudgetCallback,
    ModelFactory,
    chat_model,
    effort,
    model_name,
    usage_of,
)
from knesset.semantic import brief
from knesset.tools.lc import tools_for
from knesset.tracing import tracer

PROMPTS = Path(__file__).with_name("prompts")
MAX_FINDINGS = 6  # per task, most important first: shorter drafts, fewer claims to check
# the summarizer covers several topics: one finding per statement, so each cites its own passage
MAX_FINDINGS_BY_AGENT = {"summarizer": 12}
MAX_CALLS = 8  # model calls per specialist task (middleware)
# tool calls per task: past the cap a call is not run and the agent is told to answer with
# what it has; the verifier checks up to 12 findings, so it gets more
MAX_TOOL_CALLS = 5
MAX_TOOL_CALLS_BY_AGENT = {"verifier": 10}


class Answer(BaseModel):
    findings: list[Finding] = Field(description="Every claim with its evidence")
    gaps: str = Field(description="What could not be found or checked; empty if nothing")


class Issue(BaseModel):
    claim: str = Field(description="The draft's claim, briefly")
    problem: str = Field(description="What is wrong, and what the source shows instead")
    kind: Literal["unsupported", "missing"] = Field(
        description="unsupported: the claim is wrong, overstated or not in its source; "
        "missing: the answer needs information the findings do not have"
    )


class Verdict(BaseModel):
    status: Literal["pass", "fail"]
    issues: list[Issue] = Field(description="Empty on pass")


def prompt(name: str) -> str:
    """Shared rules, the agent's own prompt, and its part of the semantic layer."""
    parts = [(PROMPTS / f).read_text(encoding="utf-8") for f in ("common.md", f"{name}.md")]
    return "\n\n".join(parts + [brief(name)]).strip()


def middleware(max_calls: int, max_tool_calls: int) -> list:
    """Caps on model and tool calls, and prompt caching of the system prompt, tools and
    history: a tool loop resends them on every call (ignored for non-Anthropic models)."""
    from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware

    return [
        ModelCallLimitMiddleware(run_limit=max_calls, exit_behavior="end"),
        ToolCallLimitMiddleware(run_limit=max_tool_calls, exit_behavior="continue"),
        AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore"),
    ]


def subgraph(agent: str, model: Any) -> Any:
    """The specialist as a compiled LangGraph agent: model ↔ tools, then a native structured
    answer (Claude's JSON output, sent with the tools; forced tool choice is not used)."""
    return create_agent(
        model=model,
        tools=tools_for(agent),
        system_prompt=prompt(agent),
        response_format=ProviderStrategy(Verdict if agent == "verifier" else Answer),
        middleware=middleware(MAX_CALLS, MAX_TOOL_CALLS_BY_AGENT.get(agent, MAX_TOOL_CALLS)),
        name=agent,
    )


def run_agent(graph: Any, text: str, config: Any) -> tuple[list, Any]:
    """Run a `create_agent` graph and keep its messages even when the final JSON is broken
    (cut off or invalid): the answer is then None, and the caller makes the last call."""
    state: dict = {}
    try:
        for chunk in graph.stream({"messages": [HumanMessage(text)]}, config, stream_mode="values"):
            state = chunk
    except StructuredOutputError:
        pass
    return state.get("messages", []), state.get("structured_response")


def last_call(model: Any, schema: type[BaseModel], system: str, messages: list, config: Any):
    """The tool loop ran out of model calls: one more call, without tools, from what the
    tools returned, for the structured answer. Returns {"raw": message, "parsed": answer}."""
    seen = "\n\n".join(f"{m.name}: {str(m.content)[:8000]}" for m in messages
                       if isinstance(m, ToolMessage))  # fmt: skip
    text = (f"{messages[0].content}\n\nTool results so far:\n{seen or '(none)'}\n\n"
            "No more tool calls: give your final answer now from these results.")  # fmt: skip
    model = model.with_structured_output(schema, method="json_schema", include_raw=True)
    return model.invoke([SystemMessage(system), HumanMessage(text)], config)


def artifacts_of(messages: list) -> list[dict]:
    """Each tool call in the subgraph's messages, with its input and its (JSON) result."""
    calls = {c["id"]: c for m in messages if isinstance(m, AIMessage) for c in m.tool_calls}
    out = []
    for m in messages:
        if isinstance(m, ToolMessage):
            call = calls.get(m.tool_call_id, {})
            failed = m.status == "error"
            try:
                result = m.content if failed else json.loads(m.content)
            except (TypeError, ValueError):
                result, failed = m.content, True
            out.append({"tool": call.get("name", m.name), "input": call.get("args", {}),
                        "error": failed, "output": result})  # fmt: skip
    return out


def seen_refs(artifacts: list[dict]) -> dict[tuple[str, str], Evidence]:
    """Every piece of evidence the tools returned, by (type, ref) and by ("id", its id)."""
    seen: dict[tuple[str, str], Evidence] = {}
    for a in artifacts:
        out = a["output"] if isinstance(a["output"], dict) else {}
        for e in out.get("evidence", []):
            ev = Evidence(type=e["type"], ref=str(e["ref"]), url=e.get("url"))
            seen[(e["type"], norm(e["type"], str(e["ref"])))] = ev
            if e.get("id"):
                seen[("id", e["id"])] = ev
    return seen


def norm(kind: str, ref: str) -> str:
    return re.sub(r"\s+", " ", ref).strip().lower() if kind in ("sql", "calc") else ref.strip()


def keep_seen(findings: list[Finding], seen: dict[tuple[str, str], Evidence]) -> list[Finding]:
    """Evidence the tools returned, cited by its id or its exact ref, as the tool gave it (the
    model may mistype a url); a claim left without any evidence becomes low confidence."""
    out = []
    for f in findings:
        found = (seen.get(("id", e.ref.strip())) or seen.get((e.type, norm(e.type, e.ref)))
                 for e in f.evidence)  # fmt: skip
        ev = [hit for hit in found if hit]
        out.append(
            f.model_copy(update={"evidence": ev, "confidence": f.confidence if ev else "low"})
        )
    return out


def run(
    task: AgentTask, budget: Budget, models: ModelFactory = chat_model, callbacks: list = ()
) -> AgentResult:
    """One specialist task. Errors and limits come back in the result, not as exceptions.
    `callbacks` see every model and tool call (the A2A server streams tool progress with it)."""
    agent = task.agent
    with tracer().start_as_current_span(f"agent.{agent}") as span:
        span.set_attribute("agent", agent)
        span.set_attribute("task_id", task.task_id)
        span.set_attribute("instruction", task.instruction[:500])
        text = f"<context>\n{task.context}\n</context>\n\n" if task.context else ""
        text += f"Task: {task.instruction}"  # the task last, after the long context
        if task.filters:
            text += f"\n\nFilters from the user (always apply): {task.filters}"
        try:
            budget.step(f"{agent} {task.task_id}")
            model = models(agent, effort(agent))
            config = {
                "callbacks": [BudgetCallback(budget, agent), *callbacks],
                "recursion_limit": 10 * MAX_CALLS,
            }
            messages, answer = run_agent(subgraph(agent, model), text, config)
            if answer is None:  # out of model calls, or a broken final JSON
                schema = Verdict if agent == "verifier" else Answer
                last = last_call(model, schema, prompt(agent), messages, config)
                messages, answer = [*messages, last["raw"]], last["parsed"]
        except (LimitReached, RuntimeError, ValueError) as e:
            span.set_attribute("error", str(e))
            return AgentResult(task_id=task.task_id, agent=agent, error=str(e))
        usage = Usage()
        for m in messages:
            if isinstance(m, AIMessage):
                usage.add(usage_of(m, model_name(agent)))
        span.set_attribute("cost_usd", usage.cost_usd)
        artifacts = artifacts_of(messages)
        result = AgentResult(task_id=task.task_id, agent=agent, usage=usage, artifacts=artifacts)
        if answer is None:
            result.error = "no final answer"
        elif isinstance(answer, Verdict):
            result.verdict = answer.model_dump()
        else:
            limit = MAX_FINDINGS_BY_AGENT.get(agent, MAX_FINDINGS)
            result.findings = keep_seen(answer.findings, seen_refs(artifacts))[:limit]
            if answer.gaps:
                result.findings.append(
                    Finding(claim=f"Gaps: {answer.gaps}", evidence=[], confidence="low")
                )
        return result


__all__ = ["Answer", "Evidence", "Issue", "Verdict", "run"]
