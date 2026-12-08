"""Bounded model/tool execution shared by all voice-agent skills."""

from __future__ import annotations

import base64
import time
from threading import Event
from typing import Any, Callable, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context


class ToolFailure(str):
    """Spoken tool failure that must stop the workflow."""


class TransientModelError(RuntimeError):
    """A failed model request that can be retried without repeating a tool."""


class RunContext(TypedDict):
    cancel: Event
    deadline: float
    decide: Callable
    execute: Callable
    emit: Callable
    run_id: str


class RunState(TypedDict):
    history: list[dict]
    decision: dict
    frame: bytes | None
    steps: int
    last_result: str
    reply: str | None
    outcome: str


class ExecutionFlow:
    def __init__(self, *, max_steps: int = 6, timeout: float = 90):
        self.max_steps = max_steps
        self.timeout = timeout
        builder = StateGraph(RunState, context_schema=RunContext)
        builder.add_node("decide", self._decide)
        builder.add_node("execute", self._execute)
        builder.add_edge(START, "decide")
        builder.add_conditional_edges("decide", self._next("execute"))
        builder.add_conditional_edges("execute", self._next("decide"))
        self.graph = builder.compile()

    @staticmethod
    def _next(node: str):
        return lambda state: END if state["reply"] is not None else node

    @staticmethod
    def _interrupted(state: RunState, ctx: RunContext) -> dict | None:
        if ctx["cancel"].is_set():
            return {"reply": "Workflow stopped.", "outcome": "cancelled"}
        if time.monotonic() >= ctx["deadline"]:
            return {
                "reply": "The workflow ran out of time. " + state["last_result"],
                "outcome": "timeout",
            }
        return None

    def _decide(self, state: RunState, runtime: Runtime[RunContext]) -> dict:
        ctx = runtime.context
        if interrupted := self._interrupted(state, ctx):
            return interrupted
        if state["steps"] >= self.max_steps:
            return {
                "reply": "I reached the action limit. " + state["last_result"],
                "outcome": "step_limit",
            }
        def decide():
            return ctx["decide"](
                state["frame"], state["history"], ctx["deadline"] - time.monotonic()
            ) or {}

        try:
            try:
                decision = decide()
            except TransientModelError:
                if ctx["cancel"].wait(0.5) or time.monotonic() >= ctx["deadline"]:
                    return self._interrupted(state, ctx)
                ctx["emit"]("workflow_model_retry", {"run_id": ctx["run_id"]})
                decision = decide()
        except RuntimeError as error:
            if not state["last_result"]:
                raise
            ctx["emit"]("agent_error", {"stage": "model", "message": str(error)})
            return {
                "reply": state["last_result"] + " I couldn't check what to do next.",
                "outcome": "model_error",
            }
        if interrupted := self._interrupted(state, ctx):
            return interrupted
        if not decision.get("name"):
            answer = decision.get("answer", "")
            reply = answer or state["last_result"] or "I did not understand that command."
            return {"reply": reply[:320], "outcome": "completed"}
        return {"decision": decision}

    def _execute(self, state: RunState, runtime: Runtime[RunContext]) -> dict:
        ctx = runtime.context
        if interrupted := self._interrupted(state, ctx):
            return interrupted
        decision = state["decision"]
        if any(step.get("call_id") == decision["id"] for step in state["history"]):
            return {"reply": "Gemini repeated a tool call. I stopped the workflow.", "outcome": "duplicate_call"}
        step = state["steps"] + 1
        ctx["emit"]("workflow_step", {
            "run_id": ctx["run_id"], "step": step, "tool": decision["name"],
        })
        result, new_frame = ctx["execute"](decision, state["frame"])
        updates: dict[str, Any] = {"steps": step, "last_result": str(result)}
        if interrupted := self._interrupted({**state, **updates}, ctx):
            return {**updates, **interrupted}
        if isinstance(result, ToolFailure):
            return {**updates, "reply": str(result), "outcome": "tool_error"}
        content = [{"type": "text", "text": str(result)}]
        if new_frame is not None:
            content.append({
                "type": "image", "data": base64.b64encode(new_frame).decode("ascii"),
                "mime_type": "image/jpeg",
            })
        updates["history"] = [*decision["history"], {
            "type": "function_result", "name": decision["name"],
            "call_id": decision["id"], "result": content,
        }]
        updates["frame"] = new_frame if new_frame is not None else state["frame"]
        if new_frame is not None:
            updates["last_result"] = state["last_result"]
        return updates

    def run(self, *, cancel: Event, frame: bytes | None, decide, execute, emit) -> str:
        run_id = uuid4().hex
        emit("workflow_started", {"run_id": run_id})
        end_state = None
        try:
            with tracing_context(enabled=False):
                end_state = self.graph.invoke(
                    {
                        "history": [], "decision": {}, "frame": frame, "steps": 0,
                        "last_result": "", "reply": None, "outcome": "running",
                    },
                    config={"recursion_limit": 2 * self.max_steps + 4},
                    context={
                        "cancel": cancel, "deadline": time.monotonic() + self.timeout, "run_id": run_id,
                        "decide": decide, "execute": execute, "emit": emit,
                    },
                )
            return end_state["reply"]
        finally:
            emit("workflow_finished", {
                "run_id": run_id,
                "outcome": end_state["outcome"] if end_state is not None else "error",
                "steps": end_state["steps"] if end_state is not None else None,
            })
