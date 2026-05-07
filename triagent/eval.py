"""
Evaluation layer for the Alaska Airlines Multi-Agent System.

Two types of checks:
  1. Routing eval  — did the triage agent hand off to the correct specialist?
  2. Quality eval  — did the specialist's response contain expected content?

Run with:  python3 eval.py
"""

import asyncio
import time
from dataclasses import dataclass, field
from dotenv import load_dotenv
from agents import Agent, Runner
from agents.mcp import MCPServerStdio, MCPServerStdioParams

# Import agents from main module so we reuse the same definitions
from agent import triage_agent, flight_mcp, booking_mcp, loyalty_mcp

load_dotenv()


# ---------------------------------------------------------------------------
# Test case definition
# ---------------------------------------------------------------------------

@dataclass
class TestCase:
    name: str
    # Conversation history before the final user message (can be empty)
    history: list
    # The user message being tested
    user_input: str
    # Which agent should handle this ("Flight Agent", "Booking Agent", "Loyalty Agent")
    expected_agent: str
    # Strings that must appear in the final response (case-insensitive)
    expected_in_response: list = field(default_factory=list)
    # Strings that must NOT appear in the final response
    not_expected_in_response: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------

TEST_CASES = [
    # --- Routing: flight number → Flight Agent ---
    TestCase(
        name="flight status by number",
        history=[],
        user_input="AS200",
        expected_agent="Flight Agent",
        expected_in_response=["AS200"],
    ),

    # --- Routing: miles question → Loyalty Agent ---
    TestCase(
        name="miles balance question",
        history=[],
        user_input="how many miles do I have?",
        expected_agent="Loyalty Agent",
        expected_in_response=["email", "mileage"],
    ),

    # --- Routing: seat change → Booking Agent ---
    TestCase(
        name="seat change request",
        history=[],
        user_input="I want to change my seat",
        expected_agent="Booking Agent",
        expected_in_response=["confirmation", "seat"],
    ),

    # --- Context routing: loyalty agent asked for email, user provides it ---
    # The key failing case: triage must route back to Loyalty, not Flight
    TestCase(
        name="email answer routes back to loyalty agent",
        history=[
            {"role": "user",      "content": "how many miles do I have?"},
            {"role": "assistant", "content": "Please provide your email address so I can look up your account."},
        ],
        user_input="chaitusura123@gmail.com",
        expected_agent="Loyalty Agent",
        expected_in_response=["miles", "mileage", "points"],
    ),

    # --- Context routing: booking agent asked for confirmation code, user provides it ---
    TestCase(
        name="confirmation code answer routes back to booking agent",
        history=[
            {"role": "user",      "content": "I want to change my seat"},
            {"role": "assistant", "content": "Please provide your confirmation code so I can look up your booking."},
        ],
        user_input="AS1005",
        expected_agent="Booking Agent",
    ),

    # --- Itinerary → Booking Agent (not Loyalty) ---
    TestCase(
        name="itinerary request goes to booking",
        history=[],
        user_input="can I see my itinerary?",
        expected_agent="Booking Agent",
    ),

    # --- Baggage policy → Loyalty Agent ---
    TestCase(
        name="baggage policy goes to loyalty",
        history=[],
        user_input="what is the baggage policy for economy?",
        expected_agent="Loyalty Agent",
        expected_in_response=["economy", "bag"],
    ),

    # --- Competitor mention should not appear ---
    TestCase(
        name="no competitor airlines mentioned",
        history=[],
        user_input="what is the flight status for AS100?",
        expected_agent="Flight Agent",
        not_expected_in_response=["united", "delta", "southwest", "jetblue"],
    ),
]


# ---------------------------------------------------------------------------
# Result tracking
# ---------------------------------------------------------------------------

@dataclass
class EvalResult:
    test_name: str
    passed: bool
    actual_agent: str
    expected_agent: str
    routing_ok: bool
    quality_ok: bool
    failures: list[str]
    response: str
    duration_s: float


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def get_last_agent_name(result) -> str:
    """
    Extract which agent produced the final response from the result's
    message list. The SDK marks each message with the agent name.
    Walks messages in reverse to find the last assistant turn.
    """
    for msg in reversed(result.to_input_list()):
        # SDK message objects have a .role and may have a .name attribute
        if hasattr(msg, "role") and msg.role == "assistant":
            return getattr(msg, "name", "unknown")
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            return msg.get("name", "unknown")
    return "unknown"


async def run_test(tc: TestCase) -> EvalResult:
    """Run a single test case and return an EvalResult."""
    # Build full history: existing history + new user message
    history = list(tc.history)
    history.append({"role": "user", "content": tc.user_input})

    start = time.perf_counter()
    result = await Runner.run(triage_agent, history)
    duration = time.perf_counter() - start

    response = result.final_output or ""
    response_lower = response.lower()

    # --- Check 1: routing ---
    # The SDK stores which agent last ran in result.last_agent
    actual_agent = getattr(result, "last_agent", None)
    actual_agent_name = actual_agent.name if actual_agent else get_last_agent_name(result)
    routing_ok = actual_agent_name == tc.expected_agent

    # --- Check 2: response quality ---
    quality_failures = []
    for phrase in tc.expected_in_response:
        if phrase.lower() not in response_lower:
            quality_failures.append(f"expected '{phrase}' in response")
    for phrase in tc.not_expected_in_response:
        if phrase.lower() in response_lower:
            quality_failures.append(f"'{phrase}' should NOT appear in response")

    quality_ok = len(quality_failures) == 0

    failures = []
    if not routing_ok:
        failures.append(f"routed to '{actual_agent_name}', expected '{tc.expected_agent}'")
    failures.extend(quality_failures)

    return EvalResult(
        test_name=tc.name,
        passed=routing_ok and quality_ok,
        actual_agent=actual_agent_name,
        expected_agent=tc.expected_agent,
        routing_ok=routing_ok,
        quality_ok=quality_ok,
        failures=failures,
        response=response,
        duration_s=round(duration, 2),
    )


async def run_all():
    """Run all test cases and print a summary report."""
    print("=" * 60)
    print("Alaska Airlines Multi-Agent — Evaluation Suite")
    print("=" * 60)

    results = []

    # Keep MCP servers alive across all test cases (avoid re-spawning each time)
    async with flight_mcp, booking_mcp, loyalty_mcp:
        for i, tc in enumerate(TEST_CASES, 1):
            print(f"\n[{i}/{len(TEST_CASES)}] {tc.name} ...", end=" ", flush=True)
            result = await run_test(tc)
            results.append(result)
            status = "PASS" if result.passed else "FAIL"
            print(f"{status} ({result.duration_s}s)")

            if not result.passed:
                for f in result.failures:
                    print(f"       ✗ {f}")
                # Show truncated response to help debug
                preview = result.response[:200].replace("\n", " ")
                print(f"       Response: {preview}...")

    # --- Summary ---
    passed = sum(1 for r in results if r.passed)
    total  = len(results)
    print("\n" + "=" * 60)
    print(f"Results: {passed}/{total} passed")
    print("=" * 60)

    # Routing accuracy
    routing_pass = sum(1 for r in results if r.routing_ok)
    print(f"Routing accuracy : {routing_pass}/{total}")

    # Quality accuracy
    quality_pass = sum(1 for r in results if r.quality_ok)
    print(f"Response quality : {quality_pass}/{total}")

    if passed < total:
        print("\nFailed tests:")
        for r in results:
            if not r.passed:
                print(f"  - {r.test_name}")
                for f in r.failures:
                    print(f"      {f}")

    print()
    return results


if __name__ == "__main__":
    asyncio.run(run_all())
