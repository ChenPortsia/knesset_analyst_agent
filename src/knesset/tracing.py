"""OpenTelemetry → Phoenix, and Langfuse when its keys are in .env. Call setup() once in an
entry point; until then spans are no-ops."""

import base64
import os
import time
from functools import cache
from typing import Any

import httpx
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from phoenix.otel import register

from knesset.config import settings

PROJECT = "knesset"


@cache
def setup(project: str = PROJECT) -> TracerProvider:
    provider = register(
        project_name=project,
        endpoint=f"{settings().phoenix_url}/v1/traces",
        protocol="http/protobuf",
        batch=True,
        verbose=False,
    )
    add_langfuse(provider)
    enable_langsmith()
    return provider


def enable_langsmith() -> bool:
    """LangChain and LangGraph send their runs to LangSmith when LANGSMITH_* are in the process
    environment; .env is read by our settings only, so hand them over here (the key is never
    logged)."""
    s = settings()
    if not (s.langsmith_tracing and s.langsmith_api_key):
        return False
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_API_KEY"] = s.langsmith_api_key
    os.environ["LANGSMITH_PROJECT"] = s.langsmith_project
    if s.langsmith_endpoint:
        os.environ["LANGSMITH_ENDPOINT"] = s.langsmith_endpoint
    return True


def add_langfuse(provider: Any) -> None:
    """Also send every span to Langfuse, keeping Phoenix's exporter: phoenix.otel's provider
    drops its default processor when another is added unless told not to."""
    if exporter := langfuse_exporter():
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider.add_span_processor(BatchSpanProcessor(exporter), replace_default_processor=False)


def langfuse_exporter() -> object | None:
    """The same spans to Langfuse (OTLP over HTTP, Basic auth with the key pair), or None
    without keys. Keys stay in .env and are never logged."""
    s = settings()
    if not (s.langfuse_public_key and s.langfuse_secret_key):
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    token = base64.b64encode(f"{s.langfuse_public_key}:{s.langfuse_secret_key}".encode()).decode()
    return OTLPSpanExporter(
        endpoint=f"{s.langfuse_base_url.rstrip('/')}/api/public/otel/v1/traces",
        headers={"Authorization": f"Basic {token}"},
        timeout=30,  # batches carry whole prompts; the 10 s default timed out on the Mac
    )


def instrument_llm() -> None:
    """Trace every Claude call (tokens, latency) as a child span in Phoenix."""
    from openinference.instrumentation.anthropic import AnthropicInstrumentor

    instrumentor = AnthropicInstrumentor()
    if not instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.instrument(tracer_provider=setup())


def tracer(name: str = "knesset") -> trace.Tracer:
    return trace.get_tracer(name)


def flush() -> None:
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        provider.force_flush()


def trace_in_phoenix(trace_id: str, wait_s: float = 10) -> bool:
    """Poll the Phoenix REST API until the trace shows up (spans are exported in batches)."""
    url = f"{settings().phoenix_url}/v1/projects/{PROJECT}/spans"
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        resp = httpx.get(url, params={"trace_id": trace_id, "limit": 1}, timeout=5)
        if resp.status_code == 200 and resp.json()["data"]:
            return True
        time.sleep(0.5)
    return False


def span_names(trace_id: str, wait_s: float = 15) -> set[str]:
    """The names of a trace's spans in Phoenix (from every service that joined it)."""
    url = f"{settings().phoenix_url}/v1/projects/{PROJECT}/spans"
    deadline, names = time.monotonic() + wait_s, set()
    while time.monotonic() < deadline:
        resp = httpx.get(url, params={"trace_id": trace_id, "limit": 1000}, timeout=10)
        if resp.status_code == 200:
            names = {s["name"] for s in resp.json()["data"]}
            if names:
                return names
        time.sleep(1)
    return names


def trace_link(trace_id: str) -> str:
    s = settings()
    return f"{s.phoenix_public_url or s.phoenix_url}/redirects/traces/{trace_id}"


def flatten(d: dict, prefix: str = "") -> dict:
    """Span attributes as flat dotted keys, whether the API nests them or not."""
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out |= flatten(v, f"{prefix}{k}.")
        else:
            out[f"{prefix}{k}"] = v
    return out


def recent_questions(n: int = 10, pages: int = 20) -> list[dict]:
    """The last n `question` spans in Phoenix with their attributes, newest first. Pages through
    the project's spans (at most 1,000 per request, the API's cap)."""
    url = f"{settings().phoenix_url}/v1/projects/{PROJECT}/spans"
    spans: list[dict] = []
    cursor = None
    for _ in range(pages):
        params = {"limit": 1000} | ({"cursor": cursor} if cursor else {})
        resp = httpx.get(url, params=params, timeout=30)
        resp.raise_for_status()
        body = resp.json()
        spans += [s for s in body["data"] if s.get("name") == "question"]
        cursor = body.get("next_cursor")
        if not cursor or len(spans) >= n:
            break
    spans.sort(key=lambda s: s.get("start_time", ""), reverse=True)
    out = []
    for s in spans[:n]:
        a = flatten(s.get("attributes") or {})
        out.append(a | {"start_time": s.get("start_time"), "end_time": s.get("end_time"),
                        "trace_id": (s.get("context") or {}).get("trace_id")})  # fmt: skip
    return out


def trace_markdown(trace_id: str, limit: int = 1500) -> str:
    """One question's trace as Markdown, to read or share: every span in time order, indented
    under its parent, with its duration, a tool's arguments and each model or tool output
    (cut to `limit` characters). Prompts are left out (they are on the Prompts page)."""
    url = f"{settings().phoenix_url}/v1/projects/{PROJECT}/spans"
    resp = httpx.get(url, params={"trace_id": trace_id, "limit": 1000}, timeout=30)
    resp.raise_for_status()
    spans = sorted(resp.json()["data"], key=lambda s: s["start_time"])
    by_id = {s["context"]["span_id"]: s for s in spans}

    def depth(span: dict) -> int:
        d, parent = 0, span.get("parent_id")
        while parent in by_id and d < 20:
            d, parent = d + 1, by_id[parent].get("parent_id")
        return d

    lines = [f"# Trace {trace_id}", ""]
    for s in spans:
        a = flatten(s.get("attributes") or {})
        if s["name"] == "question":
            lines += [f"**Question:** {a.get('question', '')}", f"**Path:** {a.get('path', '')}",
                      f"**Cost:** ${float(a.get('cost_usd') or 0):.3f} · steps {a.get('steps')}",
                      ""]  # fmt: skip
        pad = "  " * depth(s)
        lines.append(f"{pad}- **{s['name']}** ({s.get('span_kind', '')})")
        for key in ("tool.args", "llm.model_name", "limit", "declined"):
            if a.get(key):
                lines.append(f"{pad}  - {key}: {str(a[key])[:limit]}")
        if out := a.get("output.value"):
            text = str(out)[:limit].replace("\n", " ")
            lines.append(f"{pad}  - output: {text}")
        for e in s.get("events") or []:  # an exception raised through the span, with its trace
            ea = flatten(e.get("attributes") or {})
            if e.get("name") == "exception":
                lines.append(f"{pad}  - **error:** {ea.get('exception.type')}: "
                             f"{ea.get('exception.message')}")  # fmt: skip
                if stack := ea.get("exception.stacktrace"):
                    lines += ["", "```", str(stack)[-3000:], "```", ""]
    return "\n".join(lines) + "\n"
