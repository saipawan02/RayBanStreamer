"""Bounded model/tool execution shared by all voice-agent skills."""

from __future__ import annotations

import base64
import time
from threading import Event
from typing import Any, Callable, NamedTuple, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context


class ToolFailure(str):
    """Spoken tool failure that must stop the workflow."""


class ToolImageResult(NamedTuple):
    """A tool result with a fresh JPEG frame for the next model decision."""

    text: str
    jpeg: bytes


class ToolFramesResult(NamedTuple):
    """A tool result containing labeled camera views for one model decision."""

    text: str
    frames: tuple[tuple[str, bytes], ...]


class TransientModelError(RuntimeError):
    """A failed model request that can be retried without repeating a tool."""


class RunContext(TypedDict):
    cancel: Event
    deadline: float
    decide: Callable
    execute: Callable
    emit: Callable
    completion_required: Callable[[], bool]
    run_id: str


class RunState(TypedDict):
    history: list[dict]
    decision: dict
    pending: list[dict]
    frame: bytes | None
    steps: int
    last_result: str
    reply: str | None
    outcome: str
    completion_retries: int
    reconsider: bool


class ExecutionFlow:
    def __init__(self, *, max_steps: int | None = None, timeout: float = 180):
        self.max_steps = max_steps
        self.timeout = timeout
        builder = StateGraph(RunState, context_schema=RunContext)
        builder.add_node("decide", self._decide)
        builder.add_node("execute", self._execute)
        builder.add_edge(START, "decide")
        builder.add_conditional_edges("decide", self._after_decide)
        builder.add_conditional_edges("execute", self._next("decide"))
        self.graph = builder.compile()

    @staticmethod
    def _next(node: str):
        return lambda state: END if state["reply"] is not None else node

    @staticmethod
    def _after_decide(state: RunState):
        if state["reply"] is not None:
            return END
        return "decide" if state["reconsider"] else "execute"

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
        if self.max_steps is not None and state["steps"] >= self.max_steps:
            return {
                "reply": "I reached the action limit. " + state["last_result"],
                "outcome": "step_limit",
            }
        if state["pending"]:
            return {
                "decision": state["pending"][0], "pending": state["pending"][1:],
                "reconsider": False,
            }
        def decide():
            return ctx["decide"](
                state["frame"], state["history"], ctx["deadline"] - time.monotonic()
            ) or {}

        model_started = time.monotonic()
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
        calls = decision.get("calls") or ([decision] if decision.get("name") else [])
        ctx["emit"]("model_decision", {
            "run_id": ctx["run_id"],
            "duration_ms": round((time.monotonic() - model_started) * 1000),
            "calls": [{"id": call.get("id"), "tool": call.get("name"),
                       "arguments": call.get("arguments")} for call in calls],
            "answer": decision.get("answer", "") if not calls else "",
        })
        if not calls:
            if decision.get("unverified_action"):
                return {"reply": "I couldn't verify that action. Check the robot before retrying.",
                        "outcome": "unverified_action"}
            if ctx["completion_required"]():
                if state["completion_retries"] >= 2:
                    return {
                        "reply": "The visual approach stopped without confirmed proximity.",
                        "outcome": "unverified_arrival",
                    }
                reminder = {
                    "type": "user_input", "content": [{"type": "text", "text":
                        "Visual approach is still unverified. Inspect the latest camera "
                        "frame and choose another short visual step or the available "
                        "completion tool with visible bounds or an uncertainty status."
                    }],
                }
                return {
                    "history": [*state["history"], reminder],
                    "completion_retries": state["completion_retries"] + 1,
                    "reconsider": True,
                }
            answer = decision.get("answer", "")
            reply = answer or state["last_result"] or "I did not understand that command."
            return {"reply": reply[:2000], "outcome": "completed"}
        ids = [call["id"] for call in calls]
        completed = {step.get("call_id") for step in state["history"]}
        if len(set(ids)) != len(ids) or completed.intersection(ids):
            return {"reply": "Gemini repeated a tool call. I stopped the workflow.", "outcome": "duplicate_call"}
        if self.max_steps is not None and len(calls) > self.max_steps - state["steps"]:
            return {"reply": "I reached the action limit. " + state["last_result"], "outcome": "step_limit"}
        candidate = decision.get("progress")
        user_progress = (candidate.strip() if isinstance(candidate, str)
                         and len(candidate.split()) <= 24 else "")
        progress = "I'm checking that now." if not state["history"] else ""
        if state["history"] and state["history"][-1].get("type") == "function_result":
            last_result = state["history"][-1]
            if (last_result.get("name") == "identify_device"
                    and last_result.get("arguments", {}).get("target") != "unclear"):
                progress = state["last_result"]
            else:
                progress = user_progress or "I'm checking the next step."
        if progress:
            ctx["emit"]("workflow_progress", {"run_id": ctx["run_id"], "text": progress})
        return {
            "decision": calls[0],
            "pending": calls[1:],
            "history": decision.get("history") or state["history"],
            "reconsider": False,
            "completion_retries": 0,
        }

    def _execute(self, state: RunState, runtime: Runtime[RunContext]) -> dict:
        ctx = runtime.context
        if interrupted := self._interrupted(state, ctx):
            return interrupted
        decision = state["decision"]
        step = state["steps"] + 1
        ctx["emit"]("workflow_step", {
            "run_id": ctx["run_id"], "step": step, "tool": decision["name"],
            "call_id": decision["id"],
        })
        tool_started = time.monotonic()
        result, new_frame = ctx["execute"](decision, state["frame"])
        ctx["emit"]("tool_result", {
            "run_id": ctx["run_id"], "step": step, "tool": decision["name"],
            "call_id": decision["id"], "result": str(result),
            "status": "failed" if isinstance(result, ToolFailure) else "ok",
            "duration_ms": round((time.monotonic() - tool_started) * 1000),
            "image_bytes": len(new_frame) if isinstance(new_frame, bytes) else None,
            "frame_count": len(new_frame) if isinstance(new_frame, tuple) else None,
        })
        updates: dict[str, Any] = {
            "steps": step, "last_result": str(result), "completion_retries": 0,
        }
        if interrupted := self._interrupted({**state, **updates}, ctx):
            return {**updates, **interrupted}
        if isinstance(result, ToolFailure):
            return {**updates, "reply": str(result), "outcome": "tool_error"}
        content = [{"type": "text", "text": str(result)}]
        if new_frame is not None:
            frames = (("", new_frame),) if isinstance(new_frame, bytes) else new_frame
            for label, jpeg in frames:
                if label:
                    content.append({"type": "text", "text": label})
                content.append({
                    "type": "image", "data": base64.b64encode(jpeg).decode("ascii"),
                    "mime_type": "image/jpeg",
                })
        updates["history"] = [*state["history"], {
            "type": "function_result", "name": decision["name"],
            "call_id": decision["id"], "arguments": decision.get("arguments", {}),
            "result": content,
        }]
        if isinstance(new_frame, bytes):
            updates["frame"] = new_frame
        elif new_frame:
            updates["frame"] = new_frame[-1][1]
        else:
            updates["frame"] = state["frame"]
        if new_frame is not None:
            updates["last_result"] = state["last_result"]
            # New images may change the next action, so ask the model again.
            updates["pending"] = []
        return updates

    def run(
        self, *, cancel: Event, frame: bytes | None, decide, execute, emit,
        completion_required: Callable[[], bool] = lambda: False,
    ) -> str:
        run_id = uuid4().hex
        emit("workflow_started", {"run_id": run_id})
        end_state = None
        try:
            with tracing_context(enabled=False):
                end_state = self.graph.invoke(
                    {
                        "history": [], "decision": {}, "pending": [], "frame": frame, "steps": 0,
                        "last_result": "", "reply": None, "outcome": "running",
                        "completion_retries": 0, "reconsider": False,
                    },
                    config={"recursion_limit": 2 * self.max_steps + 4
                            if self.max_steps is not None else 10000},
                    context={
                        "cancel": cancel, "deadline": time.monotonic() + self.timeout, "run_id": run_id,
                        "decide": decide, "execute": execute, "emit": emit,
                        "completion_required": completion_required,
                    },
                )
            return end_state["reply"]
        finally:
            emit("workflow_finished", {
                "run_id": run_id,
                "outcome": end_state["outcome"] if end_state is not None else "error",
                "steps": end_state["steps"] if end_state is not None else None,
            })
