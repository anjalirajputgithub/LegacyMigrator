"""
The agent: retrieve context -> propose a migration -> critique it ->
either loop back for a revision, or finalize.
"""

import logging
import re
from typing import Literal

from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.graph import StateGraph, END
from pydantic import BaseModel, Field

from app.agent.state import MigrationState
from app.agent.llm import get_llm
from app.agent.prompt import (
    PROPOSE_SYSTEM_PROMPT, PROPOSE_USER_TEMPLATE, CONTEXT_TEMPLATE,
    CRITIQUE_SYSTEM_PROMPT, CRITIQUE_USER_TEMPLATE,
    format_findings,
)
from app.rag.retrieve import retrieve_context, format_context

logger = logging.getLogger("migration_agent")

MAX_REVISIONS = 2  # never loop forever, even if the LLM keeps saying "revise"


def _extract_code_block(text: str) -> str:
    match = re.search(r"```(?:\w+)?\n(.*?)```", text, re.DOTALL)
    return match.group(1).strip() if match else text.strip()


class CritiqueResult(BaseModel):
    verdict: Literal["approve", "revise"] = Field(description="approve if the migration is correct and complete, revise otherwise")
    critique: str = Field(description="Specific, actionable feedback -- what's wrong and what to fix")


def retrieve_node(state: MigrationState) -> dict:
    """Pull similar code from the indexed repo. Optional by design: no
    repo_id, or any retrieval failure, just means 'no context' -- the
    migration still runs. RAG should improve answers, never block them."""
    repo_id = state.get("repo_id")
    if not repo_id:
        return {"context": ""}
    try:
        hits = retrieve_context(repo_id, state["source_code"])
        return {"context": format_context(hits)}
    except Exception as e:
        logger.warning("Context retrieval failed, continuing without it: %s", e)
        return {"context": ""}


def propose_node(state: MigrationState) -> dict:
    llm = get_llm()
    user_text = PROPOSE_USER_TEMPLATE.format(
        language=state["language"],
        source_code=state["source_code"],
        findings_list=format_findings(state["findings"]),
    )
    if state.get("context"):
        user_text += CONTEXT_TEMPLATE.format(context=state["context"])

    messages = [SystemMessage(content=PROPOSE_SYSTEM_PROMPT), HumanMessage(content=user_text)]

    if state.get("critique"):
        messages.append(HumanMessage(
            content=f"Your previous attempt was rejected for this reason:\n{state['critique']}\n\nTry again."
        ))

    response = llm.invoke(messages)
    return {"proposed_code": _extract_code_block(response.content)}


def critique_node(state: MigrationState) -> dict:
    llm = get_llm().with_structured_output(CritiqueResult, method="json_mode")
    messages = [
        SystemMessage(content=CRITIQUE_SYSTEM_PROMPT),
        HumanMessage(content=CRITIQUE_USER_TEMPLATE.format(
            language=state["language"],
            source_code=state["source_code"],
            findings_list=format_findings(state["findings"]),
            proposed_code=state["proposed_code"],
        )),
    ]
    result: CritiqueResult = llm.invoke(messages)
    return {
        "critique": result.critique,
        "verdict": result.verdict,
        "revision_count": state.get("revision_count", 0) + 1,
    }


def finalize_node(state: MigrationState) -> dict:
    return {
        "final_code": state["proposed_code"],
        "explanation": state["critique"] or "Migration approved with no issues on first attempt.",
    }


def route_after_critique(state: MigrationState) -> str:
    if state["verdict"] == "approve":
        return "finalize"
    if state["revision_count"] >= MAX_REVISIONS:
        return "finalize"
    return "propose"


def build_graph():
    graph = StateGraph(MigrationState)

    graph.add_node("retrieve", retrieve_node)
    graph.add_node("propose", propose_node)
    graph.add_node("critique", critique_node)
    graph.add_node("finalize", finalize_node)

    graph.set_entry_point("retrieve")
    graph.add_edge("retrieve", "propose")
    graph.add_edge("propose", "critique")
    graph.add_conditional_edges("critique", route_after_critique, {
        "propose": "propose",
        "finalize": "finalize",
    })
    graph.add_edge("finalize", END)

    return graph.compile()


migration_graph = build_graph()


def run_migration(source_code: str, language: str, findings: list[dict], repo_id: str | None = None) -> dict:
    """The one function the API layer calls."""
    initial_state: MigrationState = {
        "source_code": source_code,
        "language": language,
        "findings": findings,
        "repo_id": repo_id or "",
        "context": "",
        "proposed_code": "",
        "critique": "",
        "verdict": "",
        "revision_count": 0,
        "final_code": "",
        "explanation": "",
    }
    result = migration_graph.invoke(initial_state)
    return {
        "final_code": result["final_code"],
        "explanation": result["explanation"],
        "revisions": result["revision_count"],
    }