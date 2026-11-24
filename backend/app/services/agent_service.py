"""Numbers and a map for the Agents page: who the six agents are, how often they ran, the graph."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agents.graph import GRAPH_EDGES, GRAPH_NODES
from app.models.entities import WorkflowEvent, WorkflowRun
from app.schemas.common import EventType, RunStatus
from app.tools.registry import get_registry

# name, role, description, graph nodes it runs in, tools it may call.
AGENT_CATALOG: list[dict[str, Any]] = [
    {
        "name": "Support Supervisor",
        "role": "Classifier",
        "description": "Reads the ticket, picks one of 10 categories, sets the severity and writes the summary.",
        "nodes": ["understand_ticket", "classify_severity", "ticket_summary"],
        "tools": [],
    },
    {
        "name": "Customer Agent",
        "role": "Context",
        "description": "Loads the customer, plan, workspace, ticket history and memory notes.",
        "nodes": ["customer_context"],
        "tools": ["get_customer", "get_subscription", "get_ticket_history"],
    },
    {
        "name": "Knowledge Agent",
        "role": "Evidence",
        "description": "Finds help articles with citations and similar resolved cases.",
        "nodes": ["knowledge_retrieval"],
        "tools": ["search_docs"],
    },
    {
        "name": "Troubleshooting Agent",
        "role": "Diagnosis",
        "description": "Lists probable causes and numbered steps, and checks service status.",
        "nodes": ["troubleshooting"],
        "tools": ["check_service_status"],
    },
    {
        "name": "Resolution Agent",
        "role": "Fix planner",
        "description": "Writes the resolution plan, the customer reply and internal notes. Runs approved actions.",
        "nodes": ["resolution_planning", "execute_resolution"],
        "tools": ["update_ticket", "create_refund_request", "reset_demo_setting"],
    },
    {
        "name": "Escalation Agent",
        "role": "Hand-off",
        "description": "Sends policy cases and rejected approvals to a named team.",
        "nodes": ["escalation"],
        "tools": ["create_escalation"],
    },
]


class AgentInfo(BaseModel):
    name: str
    role: str
    description: str
    tools: list[str]
    runs: int
    avg_duration_ms: float
    last_run_at: datetime | None = None


class GraphNode(BaseModel):
    id: str
    label: str


class GraphEdge(BaseModel):
    source: str
    target: str


class AgentStats(BaseModel):
    runs_total: int
    runs_completed: int
    runs_failed: int
    avg_duration_ms: float
    total_tokens: int
    total_estimated_cost_usd: float


class AgentsResponse(BaseModel):
    agents: list[AgentInfo]
    graph: dict[str, list[Any]]
    stats: AgentStats


def _label(node: str) -> str:
    return node.replace("_", " ").capitalize()


async def overview(session: AsyncSession) -> AgentsResponse:
    # One row per node: how many times it finished, average time, latest finish.
    rows = (
        await session.execute(
            select(
                WorkflowEvent.node,
                func.count(),
                func.avg(WorkflowEvent.duration_ms),
                func.max(WorkflowEvent.created_at),
            )
            .where(WorkflowEvent.event_type == EventType.NODE_COMPLETED.value)
            .where(WorkflowEvent.node.is_not(None))
            .group_by(WorkflowEvent.node)
        )
    ).all()
    per_node = {node: (n, float(avg or 0), last) for node, n, avg, last in rows}

    registry_names = set(get_registry().names)
    agents: list[AgentInfo] = []
    for spec in AGENT_CATALOG:
        stats = [per_node[n] for n in spec["nodes"] if n in per_node]
        # An agent that runs in several nodes took part in a run once, so count the busiest node.
        runs = max((s[0] for s in stats), default=0)
        total = sum(s[0] for s in stats)
        avg = sum(s[1] * s[0] for s in stats) / total if total else 0.0
        last = max((s[2] for s in stats), default=None)
        agents.append(
            AgentInfo(
                name=spec["name"],
                role=spec["role"],
                description=spec["description"],
                tools=[t for t in spec["tools"] if t in registry_names],
                runs=runs,
                avg_duration_ms=round(avg, 1),
                last_run_at=last,
            )
        )

    run_rows = (
        await session.execute(
            select(WorkflowRun.status, WorkflowRun.created_at, WorkflowRun.completed_at)
        )
    ).all()
    durations = [
        (done - start).total_seconds() * 1000 for _, start, done in run_rows if done and start
    ]
    tokens, cost = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(WorkflowEvent.input_tokens + WorkflowEvent.output_tokens), 0
                ),
                func.coalesce(func.sum(WorkflowEvent.cost_usd), 0.0),
            )
        )
    ).one()
    stats = AgentStats(
        runs_total=len(run_rows),
        runs_completed=sum(1 for s, _, _ in run_rows if s == RunStatus.COMPLETED.value),
        runs_failed=sum(1 for s, _, _ in run_rows if s == RunStatus.FAILED.value),
        avg_duration_ms=round(sum(durations) / len(durations), 1) if durations else 0.0,
        total_tokens=int(tokens),
        total_estimated_cost_usd=round(float(cost), 6),
    )
    graph = {
        "nodes": [GraphNode(id=n, label=_label(n)).model_dump() for n in GRAPH_NODES],
        "edges": [GraphEdge(source=a, target=b).model_dump() for a, b in GRAPH_EDGES],
    }
    return AgentsResponse(agents=agents, graph=graph, stats=stats)
