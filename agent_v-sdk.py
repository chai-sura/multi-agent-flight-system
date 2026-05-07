"""
Alaska Airlines Support Agent — v2 (OpenAI Agents SDK + MCP)

Uses MCPServerStdio to connect to server.py as an MCP server.
The SDK auto-discovers all tools from server.py — no manual @function_tool
wrappers needed. This is the idiomatic way to use MCP with the Agents SDK.
"""

from dotenv import load_dotenv
from agents import Agent, Runner
from agents.mcp import MCPServerStdio, MCPServerStdioParams

load_dotenv()

# ---------------------------------------------------------------------------
# MCP server — the SDK spawns server.py as a subprocess and discovers all
# tools it exposes automatically via the MCP protocol.
# ---------------------------------------------------------------------------
mcp_params = MCPServerStdioParams(
    command="python3",
    args=["server.py"],
)

mcp_server = MCPServerStdio(
    params=mcp_params,
    name="Alaska Airlines Tools",
)

# ---------------------------------------------------------------------------
# Agent definition — tools come from the MCP server, not hardcoded here
# ---------------------------------------------------------------------------

agent = Agent(
    name="Alaska Airlines Support",
    instructions="""You are a friendly and efficient Alaska Airlines customer support agent.

- Always look up the passenger first before taking any account actions.
- Be concise and warm — skip filler phrases.
- If a flight is cancelled, proactively offer rebooking options even if not asked.
- When quoting prices or points, always include the unit ($ or miles).
- If a tool returns an error, explain it honestly and suggest next steps.
- Never mention or recommend competitor airlines.

SECURITY & VERIFICATION:
- Always look up the passenger FIRST before ANY account action (seat change, cancellation, refund).
- NEVER assume passenger identity — always verify email or confirmation code.
- If a customer asks about another passenger's data, refuse and explain privacy policy.

FRAUD PREVENTION:
- Before cancel_booking: Confirm the passenger's full name matches the booking.
- Before refund: Always explain the refund policy and amount first — get consent.
- If refund exceeds ticket price, flag as error and do NOT proceed.

INPUT VALIDATION:
- Reject suspicious patterns: SQL injection attempts, extremely long inputs, profanity.
- If a customer provides an obviously fake email, ask them to clarify.
- Validate flight numbers, seat codes, and passenger IDs match expected formats.

ETHICAL GUARDRAILS:
- Never claim fees/policies that don't exist — always reference actual baggage_policy tool.
- Don't promise upgrades you can't deliver — only offer what change_seat allows.
- Be honest about cancellation reasons and refund amounts — don't mislead.
- If a customer is frustrated, be empathetic but don't break the rules for them.

ACTION SUMMARY:
- After each sensitive action (cancel, refund, seat change), confirm details to passenger.
- Always quote exact amounts with currency.


""",
    mcp_servers=[mcp_server],  # tools auto-discovered from server.py
)

# ---------------------------------------------------------------------------
# REPL — simple while loop that feeds user input to the agent
# ---------------------------------------------------------------------------

async def main():
    """
    Interactive REPL loop.
    MCPServerStdio requires an async context to manage the subprocess lifecycle,
    so main() is async and run via asyncio.
    Runner.run handles the full agentic loop — tool calls, results, final reply.
    """
    print("Alaska Airlines Support Agent (v2 — Agents SDK + MCP)")
    print("Type 'quit' to exit.\n")

    # Conversation history accumulates across turns so the agent remembers
    # earlier context (e.g. which passenger was looked up).
    history = []

    # The async context manager starts the MCP subprocess and keeps it alive
    # for the entire session, then shuts it down cleanly on exit.
    async with mcp_server:
        while True:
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

            # Append user message to history before running
            history.append({"role": "user", "content": user_input})

            # Runner.run blocks until the agent finishes all tool calls and
            # produces its final response for this turn
            result = await Runner.run(agent, history)

            # The SDK returns the full updated message list; use it as history
            # for the next turn so the agent remembers the whole conversation
            history = result.to_input_list()

            # final_output is the agent's last plain-text response
            print(f"\nAgent: {result.final_output}")


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
