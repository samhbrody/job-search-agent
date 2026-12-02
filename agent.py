from concurrent.futures import ThreadPoolExecutor

import anthropic
from dotenv import load_dotenv

from subagents import ALL_TOOLS as TOOLS
from subagents import run_tool_with_subagents as run_tool

load_dotenv()  # reads ANTHROPIC_API_KEY from .env


def chat(model: str = "claude-sonnet-5-5", system: str = "You are a helpful assistant."):
    """Interactive chat loop with Claude. Type 'exit' or Ctrl-C to quit."""
    client = anthropic.Anthropic()  # picks up ANTHROPIC_API_KEY from the environment
    messages = []  # full conversation history, resent on every turn

    while True:
        try:
            user_input = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if user_input.lower() in {"exit", "quit"}:
            break
        if not user_input:
            continue

        messages.append({"role": "user", "content": user_input})

        # Inner loop: keep calling Claude until it stops asking for tools
        while True:
            print("claude> ", end="", flush=True)
            with client.messages.stream(
                model=model,
                max_tokens=16000,
                system=system,
                tools=TOOLS,
                messages=messages,
            ) as stream:
                for text in stream.text_stream:
                    print(text, end="", flush=True)
                response = stream.get_final_message()
            print()

            # Append the full content blocks (not just text) so history stays valid
            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason != "tool_use":
                break

            # Run every tool Claude asked for (concurrently), return all results in one user message
            tool_blocks = [b for b in response.content if b.type == "tool_use"]
            for b in tool_blocks:
                print(f"[tool] {b.name}({b.input})")
            with ThreadPoolExecutor(max_workers=len(tool_blocks)) as pool:
                outcomes = list(pool.map(lambda b: run_tool(b.name, b.input), tool_blocks))
            tool_results = [
                {
                    "type": "tool_result",
                    "tool_use_id": b.id,
                    "content": result,
                    "is_error": is_error,
                }
                for b, (result, is_error) in zip(tool_blocks, outcomes)
            ]
            messages.append({"role": "user", "content": tool_results})


if __name__ == "__main__":
    chat()
