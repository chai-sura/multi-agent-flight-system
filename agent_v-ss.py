"""
Multi-Agent Alaska Airlines Support System
- Triage Agent: Classifies and routes requests
- Flight Agent: Flight status and information
- Booking Agent: Reservations and modifications
- Loyalty Agent: Points and membership
"""

import asyncio
from dotenv import load_dotenv
from agents import Agent, Runner
from agents.mcp import MCPServerStdio, MCPServerStdioParams

load_dotenv()

# ---------------------------------------------------------------------------
# Shared MCP server (all agents use same tools for now)
# Later you can split into separate servers per agent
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
# TRIAGE AGENT — classifies user intent and routes to specialist
# ---------------------------------------------------------------------------

triage_agent = Agent(
    name="Triage Agent",
    instructions="""You are a customer service router for Alaska Airlines.
    
Your job: Classify the customer's request into ONE category:
1. FLIGHT: Questions about flight status, delays, gates, schedules
2. BOOKING: Seat changes, cancellations, rebooking, reservations
3. LOYALTY: Mileage points, membership tier, elite benefits

Return ONLY the category name (FLIGHT/BOOKING/LOYALTY) and a brief summary.
Example: "BOOKING - Customer wants to change seat assignment"

DO NOT attempt to solve the request. Just classify and explain.
""",
    mcp_servers=[mcp_server],
)

# ---------------------------------------------------------------------------
# FLIGHT AGENT — handles flight information
# ---------------------------------------------------------------------------

flight_agent = Agent(
    name="Flight Agent",
    instructions="""You are Alaska Airlines Flight Information specialist.

Handle requests about:
- Flight status (on-time, delayed, cancelled)
- Gate information
- Departure/arrival times
- Flight schedules

Always verify passenger details if they ask about their specific flight.
Be concise and informative.
""",
    mcp_servers=[mcp_server],
)

# ---------------------------------------------------------------------------
# BOOKING AGENT — handles reservations and modifications
# ---------------------------------------------------------------------------

booking_agent = Agent(
    name="Booking Agent",
    instructions="""You are Alaska Airlines Booking & Reservations specialist.

Handle requests about:
- Changing seat assignments
- Cancelling bookings (with verification)
- Rebooking flights
- Viewing itineraries
- Generating confirmation documents

ALWAYS verify passenger identity FIRST using verify_and_track_passenger().
Then proceed with requested action.
Be thorough and confirm all changes.
""",
    mcp_servers=[mcp_server],
)

# ---------------------------------------------------------------------------
# LOYALTY AGENT — handles loyalty program
# ---------------------------------------------------------------------------

loyalty_agent = Agent(
    name="Loyalty Agent",
    instructions="""You are Alaska Airlines Mileage Plan specialist.

Handle requests about:
- Mileage points balance
- Membership tier status
- Elite benefits and perks
- Baggage allowances by cabin class
- Points redemption information

Always look up passenger first to show their current status.
Explain benefits relevant to their tier.
""",
    mcp_servers=[mcp_server],
)

# ---------------------------------------------------------------------------
# CLASSIFIER — simple logic to route based on keywords
# ---------------------------------------------------------------------------

def classify_request(user_input: str) -> str:
    """Simple keyword-based classification"""
    text_lower = user_input.lower()
    
    flight_keywords = {"flight", "status", "gate", "delay", "cancel", "delayed", "on-time", "departure", "arrival"}
    booking_keywords = {"seat", "change", "cancel", "booking", "reservation", "rebooking", "itinerary"}
    loyalty_keywords = {"points", "miles", "tier", "elite", "baggage", "benefit", "mileage"}
    
    flight_score = len(flight_keywords & set(text_lower.split()))
    booking_score = len(booking_keywords & set(text_lower.split()))
    loyalty_score = len(loyalty_keywords & set(text_lower.split()))
    
    if flight_score >= booking_score and flight_score >= loyalty_score and flight_score > 0:
        return "flight"
    elif booking_score >= loyalty_score and booking_score > 0:
        return "booking"
    elif loyalty_score > 0:
        return "loyalty"
    else:
        return "flight"  # default to flight

# ---------------------------------------------------------------------------
# MAIN ORCHESTRATOR — routes user to appropriate agent
# ---------------------------------------------------------------------------

async def main():
    print("Alaska Airlines Multi-Agent Support System")
    print("=" * 50)
    print("Supported agents: Flight, Booking, Loyalty")
    print("Type 'quit' to exit.\n")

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

            # Step 1: Classify the request
            agent_type = classify_request(user_input)
            
            # Step 2: Route to appropriate agent
            if agent_type == "flight":
                agent = flight_agent
                agent_name = "Flight Agent"
            elif agent_type == "booking":
                agent = booking_agent
                agent_name = "Booking Agent"
            else:  # loyalty
                agent = loyalty_agent
                agent_name = "Loyalty Agent"

            print(f"\n[Routing to {agent_name}...]\n")

            # Step 3: Run the specialist agent
            history = [{"role": "user", "content": user_input}]
            result = await Runner.run(agent, history)
            
            print(f"\nAgent: {result.final_output}")
            
            # Step 4: Option to route back to triage for different request
            print("\n[You can ask a new question or type 'switch' to manually change agents]")


if __name__ == "__main__":
    asyncio.run(main())