import json
from concurrent.futures import ThreadPoolExecutor

import tools
from agent_loop import run_agent

SUBAGENT_MODEL = "claude-sonnet-5-5"
MAX_PARALLEL = 5  # cap on sub-agents running at the same time

SUBAGENT_SYSTEM = (
    "You are a sub-agent. You are given one focused task by a parent agent. "
    "Use your tools if needed, then reply with a concise, self-contained result. "
    "The parent can't see your tool calls, only your final reply."
)


def _run_one(index: int, task: str) -> dict:
    print(f"[sub {index}] started: {task[:80]}", flush=True)
    try:
        # Sub-agents get the leaf tools only (no run_subagents), so they can't spawn more.
        result = run_agent(
            task,
            tools=tools.TOOLS,
            run_tool=tools.run_tool,
            model=SUBAGENT_MODEL,
            system=SUBAGENT_SYSTEM,
        )
    except Exception as e:
        result = f"Sub-agent failed: {type(e).__name__}: {e}"
    print(f"[sub {index}] done", flush=True)
    return {"task": task, "result": result}


def run_subagents(tasks: list[str]) -> str:
    """Run each task in its own sub-agent, all at once. Returns JSON results in task order."""
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
        results = list(pool.map(lambda it: _run_one(*it), enumerate(tasks, 1)))
    return json.dumps(results)


SUBAGENT_TOOL = {
    "name": "run_subagents",
    "description": (
        "Run several independent tasks in parallel, each in its own sub-agent with "
        "its own tools and context. Use this to fan out work (e.g. read several "
        "sheets, or answer several separate questions) instead of doing them one "
        "by one. Each task must be fully self-contained: sub-agents can't see this "
        "conversation. Returns a JSON array of {task, result} in the same order."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "items": {"type": "string"},
                "description": "One self-contained instruction per sub-agent.",
            }
        },
        "required": ["tasks"],
        "additionalProperties": False,
    },
}

# What the main (parent) agent sees: the leaf tools plus the ability to delegate.
ALL_TOOLS = tools.TOOLS + [SUBAGENT_TOOL]


def run_tool_with_subagents(name: str, tool_input: dict) -> tuple[str, bool]:
    if name == "run_subagents":
        try:
            return run_subagents(**tool_input), False
        except Exception as e:
            return f"{type(e).__name__}: {e}", True
    return tools.run_tool(name, tool_input)
