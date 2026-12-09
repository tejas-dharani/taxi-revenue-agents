"""Generic, bounded LLM tool-calling loop (no taxi knowledge, no shared state).

Each call builds a fresh message list, so two agents using this loop never see
each other's messages.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage


class StepLimit(RuntimeError):
    pass


class Done(Exception):
    """Raised by a final tool to end the loop with a value."""

    def __init__(self, value: Any):
        self.value = value


def make_model(env_var: str = "MODEL"):
    from dotenv import load_dotenv
    from langchain.chat_models import init_chat_model

    load_dotenv()
    name = os.environ.get(env_var) or os.environ.get("MODEL") or "anthropic:claude-opus-5-5"
    return init_chat_model(name, max_tokens=4096), name


def tool_spec(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


def _text(msg: AIMessage) -> str:
    c = msg.content
    if isinstance(c, str):
        return c
    return "".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")


def run_loop(
    model,
    *,
    agent: str,
    system: str,
    user: str,
    specs: list[dict],
    handlers: dict[str, Callable[[dict], Any]],
    max_steps: int,
    log: Callable[[dict], None],
    final_tool: str,
) -> Any:
    """Run until a handler raises Done(value).

    Bound: `max_steps` tool calls, then ONE wrap-up turn in which only `final_tool` is
    offered. No final call by then -> StepLimit.
    """
    full = model.bind_tools(specs)
    final_only = model.bind_tools([s for s in specs if s["function"]["name"] == final_tool])
    messages: list = [SystemMessage(system), HumanMessage(user)]
    calls = 0
    turns = 0
    wrap_up = False
    while turns < max_steps * 2 + 1:
        turns += 1
        ai: AIMessage = (final_only if wrap_up else full).invoke(messages)
        messages.append(ai)
        log({"kind": "llm", "agent": agent, "wrap_up": wrap_up, "text": _text(ai)[:2000],
             "tool_calls": [{"name": t["name"], "args": t["args"]} for t in ai.tool_calls]})
        if not ai.tool_calls:
            if wrap_up:
                break
            messages.append(HumanMessage(f"Use the tools. Finish by calling {final_tool}."))
            continue
        for tc in ai.tool_calls:
            if calls >= max_steps and not (wrap_up and tc["name"] == final_tool):
                content = json.dumps({"error": "tool budget exhausted; not run"})
            else:
                calls += 1
                fn = handlers.get(tc["name"])
                try:
                    if fn is None:
                        raise ValueError(f"unknown tool {tc['name']}")
                    content = json.dumps(fn(tc["args"]), default=str)
                except Done as d:
                    log({"kind": "tool_result", "agent": agent, "tool": tc["name"], "ok": True, "final": True})
                    return d.value
                except Exception as e:  # tool errors go back to the model, which can fix its call
                    content = json.dumps({"error": f"{type(e).__name__}: {e}"})
                    log({"kind": "tool_result", "agent": agent, "tool": tc["name"], "ok": False, "error": str(e)})
            messages.append(ToolMessage(content=content[:20000], tool_call_id=tc["id"]))
        if wrap_up:
            break
        if calls >= max_steps:
            wrap_up = True
            messages.append(HumanMessage(f"Tool budget exhausted. Call {final_tool} now with your best "
                                         "result from what you have already seen."))
    raise StepLimit(f"{agent}: no final answer within {max_steps} tool calls + 1 wrap-up turn")
