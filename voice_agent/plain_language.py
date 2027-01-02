"""Keep technical details out of everything the wearer hears; logs retain the originals."""

from __future__ import annotations

import re

MODEL_TROUBLE = "I'm having trouble answering right now. Please try again in a moment."
STOPPED = "Stopped."
NOT_DONE = "I couldn't do that. Please try saying it another way."
NO_ANSWER = "I couldn't get a clear answer. Please ask again."

TECHNICAL = re.compile(
    r"[{}]|https?://|\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[a-z]+(?:_[a-z]+)+\b|\b\w+Error\b"
    r"|\b(?:mcp|llm|api|json|http|url|ip address|rtsp|schemas?|servos?|endpoints?|payload|persona"
    r"|workflow|traceback|exception\w*|arguments|gemini|qwen|claude|minicpm|localhost|tool calls?"
    r"|(?:status|balance|skill|control|media) (?:service|phase|session|server))\b",
    re.IGNORECASE,
)
STRUCTURED = re.compile(r"\{.*(?:\}|$)", re.DOTALL)
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
ROBOTS = (("tonypi", "TonyPi"), ("rospug", "RoSPug"), ("reachy", "Reachy"),
          ("pugruns", "the run reports"), ("cast", "the projector"), ("projector", "the projector"))
HOT = re.compile(r"\btoo hot\b|\bcooling\b|\boverheat", re.IGNORECASE)
# The request may have reached the robot, so never suggest that nothing happened.
UNCERTAIN = re.compile(r"did not confirm (?!\w*status)|returned from|follow-up status"
                       r"|not confirmed|did not answer|timed? ?out", re.IGNORECASE)
UNREACHABLE = re.compile(r"could not (?:reach|read|discover)|unreachable|unhealthy|health check"
                         r"|status failed|did not confirm|URLError|connect", re.IGNORECASE)


def is_technical(text: str) -> bool:
    return bool(TECHNICAL.search(text))


def _robot(text: str) -> str:
    lowered = text.lower()
    return next((name for key, name in ROBOTS if key in lowered), "it")


def explain_failure(text: str) -> str:
    """Say what a failure means for the wearer. Clear, everyday messages pass through."""
    if text.strip().lower().startswith("workflow stopped"):
        return STOPPED
    if not is_technical(text) and not HOT.search(text):
        return text
    robot = _robot(text)
    subject = "The robot" if robot == "it" else robot
    if HOT.search(text):
        return f"{subject} is too warm and is cooling down. Try again in a few minutes."
    if UNCERTAIN.search(text):
        return f"I couldn't tell whether that worked. Please check {robot} before trying again."
    if UNREACHABLE.search(text):
        return f"I can't reach {robot} right now. Please check that it's switched on."
    return NOT_DONE


def plain_answer(text: str) -> str:
    """Drop technical sentences from an answer and keep the rest."""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # Keep a link's label, not its address.
    if not is_technical(text):
        return text
    kept = [part.strip() for part in SENTENCE.split(STRUCTURED.sub(" {} ", text))
            if part.strip() and not is_technical(part)]
    return " ".join(kept) or NO_ANSWER
