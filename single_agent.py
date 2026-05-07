"""
Alaska Airlines Support Agent

Connects to server.py via MCP stdio transport, discovers all available tools
dynamically, converts them to OpenAI function-calling format, and runs an
interactive agent loop with the following guardrails:

  1. Max tool rounds     — hard cap of 10 tool-call iterations per user turn
  2. Human confirmation  — change_seat and cancel_booking require explicit
                           "yes" from the user before executing
  3. JSON validation     — tool arguments from the model are validated before
                           being sent to the MCP server
  4. Token budget        — tracks cumulative token usage and warns at 80% of
                           a configurable limit (default 10,000 tokens)
  5. Output filtering    — any agent response mentioning a competitor airline
                           is sanitised before being shown to the user
"""

import asyncio
import json
import re
import sys

from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openai import AsyncOpenAI

load_dotenv()

# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """You are a friendly and efficient Alaska Airlines customer support agent.

Guidelines:
- Always look up the passenger first before performing any account actions.
- Keep responses concise and warm — no unnecessary filler.
- If a flight is cancelled, proactively offer rebooking options even if the
  customer hasn't asked.
- When quoting prices or points, always include the unit ($ / miles).
- Never make up information; if a tool returns an error, tell the customer
  honestly and suggest next steps.
"""

# ---------------------------------------------------------------------------
# Guardrail constants
# ---------------------------------------------------------------------------

# Maximum number of tool-call rounds per user turn before the loop is aborted
MAX_TOOL_ROUNDS = 10

# Token budget — warn at 80%, hard-stop at 100%
TOKEN_BUDGET = 10_000
TOKEN_WARN_THRESHOLD = int(TOKEN_BUDGET * 0.8)

# Tools that modify state and require explicit user confirmation before running
CONFIRMATION_REQUIRED_TOOLS = {"change_seat", "cancel_booking"}

# Competitor airline names to scrub from agent output.
# Regex matches whole words, case-insensitive.
COMPETITOR_PATTERN = re.compile(
    r"\b(United|Delta|American Airlines|Southwest|JetBlue|Spirit|Frontier"
    r"|Allegiant|Sun Country|Hawaiian Airlines)\b",
    re.IGNORECASE,
)

SERVER_CMD  = sys.executable
SERVER_ARGS = ["server.py"]


# ---------------------------------------------------------------------------
# Schema conversion
# ---------------------------------------------------------------------------

def mcp_schema_to_openai(tool) -> dict:
    """
    Convert a single MCP tool definition to the OpenAI function-calling format.

    MCP:    { name, description, inputSchema (JSON Schema) }
    OpenAI: { type: "function", function: { name, description, parameters } }
    """
    return {
        "type": "function",
        "function": {
            "name":        tool.name,
            "description": tool.description or "",
            "parameters":  tool.inputSchema,
        },
    }


# ---------------------------------------------------------------------------
# Guardrail helpers
# ---------------------------------------------------------------------------

def validate_tool_arguments(func_name: str, raw_args: str) -> tuple[dict | None, str | None]:
    """
    Guardrail 3 — JSON parse validation.

    Attempt to parse the model's raw argument string as JSON.
    Returns (parsed_dict, None) on success, (None, error_message) on failure.
    We validate here rather than letting the MCP server blow up with an
    opaque error, which would confuse the model and waste a tool round.
    """
    try:
        parsed = json.loads(raw_args)
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON arguments for '{func_name}': {exc}"

    # Arguments must be a dict (JSON object), not a bare value
    if not isinstance(parsed, dict):
        return None, f"Arguments for '{func_name}' must be a JSON object, got {type(parsed).__name__}"

    return parsed, None


def filter_competitor_mentions(text: str) -> str:
    """
    Guardrail 5 — Output filtering.

    Replace any competitor airline name with "[competitor airline]" so the
    agent never directs customers away from Alaska Airlines.
    """
    return COMPETITOR_PATTERN.sub("[competitor airline]", text)


def confirm_with_user(func_name: str, func_args: dict) -> bool:
    """
    Guardrail 2 — Human-in-the-loop confirmation for side-effect tools.

    Prints a summary of what the tool will do and prompts the user.
    Returns True if the user confirms, False otherwise.
    """
    print(f"\n  [Confirmation required for '{func_name}']")

    # Show a human-readable summary of the action about to be taken
    if func_name == "cancel_booking":
        print(f"  The agent wants to cancel booking ID {func_args.get('booking_id')}.")
    elif func_name == "change_seat":
        print(f"  The agent wants to change passenger {func_args.get('passenger_id')}'s "
              f"seat to {func_args.get('new_seat')}.")
    else:
        # Fallback: show raw args
        print(f"  Arguments: {json.dumps(func_args, indent=2)}")

    try:
        answer = input("  Proceed? (yes/no): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False

    return answer in {"yes", "y"}


# ---------------------------------------------------------------------------
# Token budget tracker
# ---------------------------------------------------------------------------

class TokenBudget:
    """
    Guardrail 4 — Cumulative token usage across all API calls in a session.

    Reads token counts from each OpenAI response's usage field and
    warns the user when approaching the budget ceiling.
    """

    def __init__(self, limit: int):
        self.limit = limit
        self.used  = 0

    def consume(self, usage) -> bool:
        """
        Add tokens from an API response's usage object.
        Returns True if budget is exhausted and the loop should stop.
        """
        if usage is None:
            return False

        self.used += usage.total_tokens

        remaining = self.limit - self.used
        pct = (self.used / self.limit) * 100

        if self.used >= self.limit:
            print(f"\n  [Token budget exhausted: {self.used}/{self.limit} tokens used. "
                  f"Ending session.]")
            return True  # Signal: stop the loop

        if self.used >= TOKEN_WARN_THRESHOLD:
            print(f"\n  [Token budget warning: {self.used}/{self.limit} tokens used "
                  f"({pct:.0f}%) — {remaining} remaining]")

        return False  # Budget still available


# ---------------------------------------------------------------------------
# MCP tool caller
# ---------------------------------------------------------------------------

async def call_mcp_tool(session: ClientSession, name: str, arguments: dict) -> str:
    """
    Execute a tool on the MCP server and return its result as a string.
    MCP results are lists of content blocks; we join all text blocks.
    """
    result = await session.call_tool(name, arguments=arguments)
    parts  = [block.text for block in result.content if hasattr(block, "text")]
    return "\n".join(parts) if parts else "(no output)"


# ---------------------------------------------------------------------------
# Agent loop
# ---------------------------------------------------------------------------

async def agent_loop(session: ClientSession, openai_tools: list[dict]):
    """
    Interactive chat loop with all guardrails active.

    Per user turn:
      - Runs up to MAX_TOOL_ROUNDS tool-call iterations (Guardrail 1)
      - Validates JSON args before each tool call (Guardrail 3)
      - Prompts for confirmation on side-effect tools (Guardrail 2)
      - Tracks token usage and warns/stops at budget limits (Guardrail 4)
      - Filters competitor names from final responses (Guardrail 5)
    """
    client  = AsyncOpenAI()
    budget  = TokenBudget(TOKEN_BUDGET)
    messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]

    print("Alaska Airlines Support Agent ready. Type 'quit' to exit.\n")

    while True:
        # --- Collect user input ---
        try:
            user_input = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break

        if user_input.lower() in {"quit", "exit", "bye"}:
            print("Agent: Thanks for contacting Alaska Airlines. Have a great flight!")
            break

        if not user_input:
            continue

        messages.append({"role": "user", "content": user_input})

        # --- Agentic inner loop (one user turn, up to MAX_TOOL_ROUNDS) ---
        tool_rounds = 0

        while True:

            # Guardrail 1 — abort if model is stuck in a tool-calling spiral
            if tool_rounds >= MAX_TOOL_ROUNDS:
                print(f"\n  [Guardrail] Reached maximum tool rounds ({MAX_TOOL_ROUNDS}). "
                      f"Stopping tool use for this turn.")
                # Ask the model for a plain-text answer with tools disabled
                response = await client.chat.completions.create(
                    model="gpt-4o",
                    messages=messages,
                    # Disable tools so the model is forced to respond in text
                    tool_choice="none",
                )
                final_msg = response.choices[0].message
                messages.append(final_msg)
                budget.consume(response.usage)
                safe_output = filter_competitor_mentions(final_msg.content or "")
                print(f"\nAgent: {safe_output}")
                break

            response = await client.chat.completions.create(
                model="gpt-4o",
                messages=messages,
                tools=openai_tools,
                tool_choice="auto",
            )

            message = response.choices[0].message
            messages.append(message)

            # Guardrail 4 — check token budget after every API call
            if budget.consume(response.usage):
                break  # Budget exhausted; end session

            # No tool calls — model produced its final response for this turn
            if not message.tool_calls:
                # Guardrail 5 — scrub competitor names before displaying
                safe_output = filter_competitor_mentions(message.content or "")
                print(f"\nAgent: {safe_output}")
                break

            # --- Process each tool call the model requested ---
            tool_rounds += 1

            for tool_call in message.tool_calls:
                func_name = tool_call.function.name
                raw_args  = tool_call.function.arguments

                # Guardrail 3 — validate JSON before sending to MCP server
                func_args, parse_error = validate_tool_arguments(func_name, raw_args)

                if parse_error:
                    # Feed the error back so the model can self-correct
                    print(f"  [Guardrail] JSON validation failed: {parse_error}")
                    messages.append({
                        "role":         "tool",
                        "tool_call_id": tool_call.id,
                        "content":      f"Error: {parse_error}",
                    })
                    continue

                # Guardrail 2 — require human approval for state-changing tools
                if func_name in CONFIRMATION_REQUIRED_TOOLS:
                    approved = confirm_with_user(func_name, func_args)
                    if not approved:
                        # Tell the model the action was declined by the user
                        print(f"  [Action declined by user]")
                        messages.append({
                            "role":         "tool",
                            "tool_call_id": tool_call.id,
                            "content":      "Action cancelled: the customer declined to proceed.",
                        })
                        continue

                # All guardrails passed — execute the tool
                print(f"  [calling tool: {func_name}({func_args})]")
                tool_result = await call_mcp_tool(session, func_name, func_args)

                # Feed the tool result back into the conversation
                messages.append({
                    "role":         "tool",
                    "tool_call_id": tool_call.id,
                    "content":      tool_result,
                })

            # Loop back — model will read tool results and decide next step


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main():
    """
    Spawns server.py as a stdio MCP subprocess, performs the MCP handshake,
    discovers and converts tools, then starts the agent loop.
    """
    server_params = StdioServerParameters(
        command=SERVER_CMD,
        args=SERVER_ARGS,
        env=None,  # Inherit current environment (includes .env vars)
    )

    print("Starting MCP server (server.py)...")

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:

            # MCP handshake — required before any other MCP call
            await session.initialize()

            # Dynamically discover all tools the server exposes
            tools_response = await session.list_tools()
            mcp_tools      = tools_response.tools

            print(f"Discovered {len(mcp_tools)} tools: {[t.name for t in mcp_tools]}")

            # Convert MCP schemas → OpenAI function-calling format
            openai_tools = [mcp_schema_to_openai(t) for t in mcp_tools]

            await agent_loop(session, openai_tools)


if __name__ == "__main__":
    asyncio.run(main())
