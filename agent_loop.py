import anthropic
from dotenv import load_dotenv

load_dotenv()


def run_agent(
    task: str,
    tools: list,
    run_tool,
    model: str = "claude-sonnet-5-5",
    system: str = "You are a helpful assistant.",
    max_turns: int = 10,
) -> str:
    """Run one self-contained agent loop on a task and return its final text.

    Non-interactive and non-streaming: this is what sub-agents run.
    `run_tool(name, input) -> (result_text, is_error)` executes tool calls.
    """
    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": task}]

    for _ in range(max_turns):
        response = client.messages.create(
            model=model,
            max_tokens=16000,
            system=system,
            tools=tools,
            messages=messages,
        )
        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason != "tool_use":
            return "".join(b.text for b in response.content if b.type == "text")

        tool_results = []
        for block in response.content:
            if block.type == "tool_use":
                result, is_error = run_tool(block.name, block.input)
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": result,
                        "is_error": is_error,
                    }
                )
        messages.append({"role": "user", "content": tool_results})

    return f"(stopped after {max_turns} turns without finishing)"
