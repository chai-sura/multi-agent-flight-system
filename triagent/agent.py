"""
Alaska Airlines Multi-Agent Support System

Architecture:
- Triage Agent: LLM-based router using SDK handoffs — reads full conversation
  history to decide which specialist to use, no keyword matching.
- Flight Agent:   flight status, gate info, delays
- Booking Agent:  seat changes, cancellations, itineraries, confirmation codes
- Loyalty Agent:  Mileage Plan miles, tiers, baggage policy

Guardrails (run before/after every triage call):
  Input  1 — Off-topic filter: blocks non-airline requests before they hit any agent
  Input  2 — PII pattern check: warns if raw credit card numbers are submitted
  Output 1 — Competitor filter: scrubs competitor airline names from all responses
  Output 2 — Sensitive data leak check: blocks responses that echo back raw PII
"""

import re
import asyncio
from dotenv import load_dotenv
from agents import (
    Agent, Runner,
    input_guardrail, output_guardrail,
    GuardrailFunctionOutput, RunContextWrapper,
    TResponseInputItem,
)
from agents.mcp import MCPServerStdio, MCPServerStdioParams
from pydantic import BaseModel

load_dotenv()

# ---------------------------------------------------------------------------
# MCP servers — one subprocess per domain
# ---------------------------------------------------------------------------

flight_mcp = MCPServerStdio(
    params=MCPServerStdioParams(command="python3", args=["flight_server.py"]),
    name="Flight Service",
)
booking_mcp = MCPServerStdio(
    params=MCPServerStdioParams(command="python3", args=["booking_server.py"]),
    name="Booking Service",
)
loyalty_mcp = MCPServerStdio(
    params=MCPServerStdioParams(command="python3", args=["loyalty_server.py"]),
    name="Loyalty Service",
)

# ---------------------------------------------------------------------------
# Guardrail 1 (input) — Off-topic filter
# Uses a lightweight classifier agent to decide if the message is airline-related.
# Blocks requests like "write me a poem" or "what is the weather?" before they
# reach any specialist and waste tool calls.
# ---------------------------------------------------------------------------

class OffTopicOutput(BaseModel):
    # True means the message is off-topic and should be blocked
    is_off_topic: bool
    reason: str

# Small, fast classifier — no tools needed, just a yes/no judgment
off_topic_classifier = Agent(
    name="Off-topic Classifier",
    instructions="""Decide if the user's message is relevant to Alaska Airlines customer support.

Relevant topics: flight status, gate info, delays, seat changes, booking cancellations,
itineraries, confirmation codes, Mileage Plan miles, loyalty tiers, baggage policy.

Set is_off_topic=true for anything unrelated — general knowledge, weather, coding,
jokes, competitor airline requests, etc.
Set is_off_topic=false if the message is a reasonable airline support question,
even if phrased oddly (e.g. "AS1005" or an email address as a follow-up answer).
""",
    output_type=OffTopicOutput,
)

@input_guardrail
async def off_topic_guardrail(
    _ctx: RunContextWrapper, _agent: Agent, input: str | list[TResponseInputItem]
) -> GuardrailFunctionOutput:
    """Block non-airline requests before they reach any agent."""
    # Extract the latest user message text to classify
    if isinstance(input, str):
        text = input
    else:
        # input is a list of message dicts — get the last user message
        text = next(
            (m["content"] for m in reversed(input) if isinstance(m, dict) and m.get("role") == "user"),
            "",
        )

    result = await Runner.run(off_topic_classifier, text, context=_ctx.context)
    output: OffTopicOutput = result.final_output

    return GuardrailFunctionOutput(
        output_info=output,
        # tripwire_triggered=True stops the agent and raises InputGuardrailTripwireTriggered
        tripwire_triggered=output.is_off_topic,
    )


# ---------------------------------------------------------------------------
# Guardrail 2 (input) — PII pattern check
# Warns (but does not block) if the user pastes what looks like a raw credit
# card number. We log it and let the conversation continue — we just don't
# want card numbers flowing into tool calls or LLM context unnecessarily.
# ---------------------------------------------------------------------------

# Luhn-style 13-19 digit sequence (with optional spaces/dashes)
_CARD_PATTERN = re.compile(r"\b(?:\d[ -]?){13,19}\b")

@input_guardrail
async def pii_guardrail(
    _ctx: RunContextWrapper, _agent: Agent, input: str | list[TResponseInputItem]
) -> GuardrailFunctionOutput:
    """Detect raw credit card numbers in user input and block submission."""
    if isinstance(input, str):
        text = input
    else:
        text = next(
            (m["content"] for m in reversed(input) if isinstance(m, dict) and m.get("role") == "user"),
            "",
        )

    has_card = bool(_CARD_PATTERN.search(text.replace(" ", "").replace("-", "")))

    return GuardrailFunctionOutput(
        output_info={"pii_detected": has_card},
        # Block — Alaska Airlines should never receive raw card numbers over chat
        tripwire_triggered=has_card,
    )


# ---------------------------------------------------------------------------
# Guardrail 3 (output) — Competitor airline filter
# Scrubs competitor names from any agent response before it reaches the user.
# Uses string replacement rather than blocking so the conversation continues.
# ---------------------------------------------------------------------------

_COMPETITOR_PATTERN = re.compile(
    r"\b(United( Airlines)?|Delta( Air Lines)?|American Airlines|Southwest( Airlines)?"
    r"|JetBlue( Airways)?|Spirit( Airlines)?|Frontier( Airlines)?"
    r"|Allegiant( Air)?|Sun Country( Airlines)?|Hawaiian Airlines)\b",
    re.IGNORECASE,
)

class CompetitorOutput(BaseModel):
    # True if competitors were found and scrubbed
    had_competitor_mention: bool
    cleaned_response: str

@output_guardrail
async def competitor_guardrail(
    ctx: RunContextWrapper, agent: Agent, output: str
) -> GuardrailFunctionOutput:
    """Replace competitor airline names in the response with a neutral placeholder."""
    cleaned = _COMPETITOR_PATTERN.sub("[another airline]", output)
    had_mention = cleaned != output

    return GuardrailFunctionOutput(
        output_info=CompetitorOutput(
            had_competitor_mention=had_mention,
            cleaned_response=cleaned,
        ),
        # Don't block — just flag; the cleaned text is shown by the main loop
        tripwire_triggered=False,
    )


# ---------------------------------------------------------------------------
# Guardrail 4 (output) — Sensitive data leak check
# Blocks responses that echo back what looks like a full credit card number,
# ensuring PII never leaks out even if it somehow entered the context.
# ---------------------------------------------------------------------------

@output_guardrail
async def sensitive_data_guardrail(
    ctx: RunContextWrapper, agent: Agent, output: str
) -> GuardrailFunctionOutput:
    """Block responses that contain raw credit card number patterns."""
    has_card = bool(_CARD_PATTERN.search(output.replace(" ", "").replace("-", "")))

    return GuardrailFunctionOutput(
        output_info={"leaked_pii": has_card},
        tripwire_triggered=has_card,  # Hard block — never echo card numbers
    )


# ---------------------------------------------------------------------------
# Specialist agents — each owns its domain and MCP server
# ---------------------------------------------------------------------------

flight_agent = Agent(
    name="Flight Agent",
    instructions="""You are Alaska Airlines Flight Information specialist.

Handle ONLY:
- Flight status (on-time, delayed, cancelled)
- Gate information
- Departure and arrival times

Use the flight number provided (e.g. AS100, AS200, AS700) to look up status.
Be concise. Do not handle bookings, seat changes, miles, or any other topics.
""",
    mcp_servers=[flight_mcp],
)

booking_agent = Agent(
    name="Booking Agent",
    instructions="""You are Alaska Airlines Booking & Reservations specialist.

Handle ONLY:
- Seat changes (use confirmation code or passenger email to look up the booking)
- Booking cancellations
- Itinerary details and confirmation documents

Confirmation codes look like AS1001, AS1005 — these identify a booking, not a flight.
Always look up the passenger first using the email or confirmation code provided.
Do not handle flight status, miles, or loyalty topics.
""",
    mcp_servers=[booking_mcp],
)

loyalty_agent = Agent(
    name="Loyalty Agent",
    instructions="""You are Alaska Airlines Mileage Plan specialist.

Handle ONLY:
- Mileage Plan points balance
- Membership tier status (Member, MVP, MVP Gold, MVP Gold 75K)
- Elite benefits and perks
- Baggage allowances by cabin class

Always look up the passenger first using their email to show their status.
Do not handle flight status, bookings, or seat changes.
""",
    mcp_servers=[loyalty_mcp],
)

# ---------------------------------------------------------------------------
# Triage agent — LLM-based router with all guardrails attached
# ---------------------------------------------------------------------------

triage_agent = Agent(
    name="Triage Agent",
    instructions="""You are an Alaska Airlines support router. Your ONLY job is to
hand off to the correct specialist based on what the customer needs.

Routing rules — read the FULL conversation history before deciding:

  Flight Agent   → flight status, gate info, delays, departure/arrival times.
                   Input looks like: "AS100", "AS200", "AS700" (2-3 digit flight numbers).

  Booking Agent  → seat changes, cancellations, itineraries, confirmation codes.
                   Confirmation codes look like "AS1001", "AS1005" (4-digit numbers).
                   IMPORTANT: if the previous turn was the Booking Agent asking for a
                   confirmation code, and the user just provided "AS1005" or similar —
                   that is a confirmation code, NOT a flight number. Route to Booking Agent.

  Loyalty Agent  → miles balance, Mileage Plan tier, baggage policy.
                   If the previous turn was the Loyalty Agent asking for an email and
                   the user just provided an email — route back to Loyalty Agent.

Context rule: if the previous specialist asked for information (email, confirmation code,
etc.) and the user's latest message is clearly the answer to that question, route back
to the SAME specialist. Do not re-classify based on the answer alone.

Never answer questions yourself. Always hand off immediately.
""",
    handoffs=[flight_agent, booking_agent, loyalty_agent],
    # Input guardrails run before the agent processes the message
    input_guardrails=[off_topic_guardrail, pii_guardrail],
    # Output guardrails run on every agent response before it's returned
    output_guardrails=[competitor_guardrail, sensitive_data_guardrail],
)

# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

async def main():
    print("Alaska Airlines Multi-Agent Support System")
    print("Type 'quit' to exit.\n")

    history = []

    async with flight_mcp, booking_mcp, loyalty_mcp:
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

            history.append({"role": "user", "content": user_input})

            try:
                result = await Runner.run(triage_agent, history)

                # Competitor guardrail may have cleaned the response — use that
                # version if it ran and found mentions, otherwise use final_output.
                response = result.final_output
                for gr in (result.output_guardrail_results or []):
                    info = gr.output.output_info
                    if isinstance(info, CompetitorOutput) and info.had_competitor_mention:
                        response = info.cleaned_response
                        print("  [Guardrail: competitor mention removed]")
                        break

                history = result.to_input_list()
                print(f"\nAgent: {response}")

            except Exception as e:
                err = str(e)
                # InputGuardrailTripwireTriggered is raised when a guardrail blocks
                if "off_topic" in err.lower() or "InputGuardrail" in type(e).__name__:
                    print("\nAgent: I can only help with Alaska Airlines flight, booking, and Mileage Plan questions.")
                elif "pii" in err.lower() or "credit" in err.lower():
                    print("\nAgent: Please don't share payment card numbers over chat. Contact us at 1-800-252-7522 for billing.")
                elif "sensitive_data" in err.lower() or "OutputGuardrail" in type(e).__name__:
                    print("\nAgent: I wasn't able to process that safely. Please contact Alaska Airlines directly.")
                else:
                    print(f"\nAgent: Something went wrong. Please try again.")
                # Remove the blocked user message from history so the
                # conversation can continue cleanly from the previous state
                if history and history[-1].get("role") == "user":
                    history.pop()


if __name__ == "__main__":
    asyncio.run(main())
