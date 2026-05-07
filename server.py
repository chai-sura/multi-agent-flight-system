"""
Alaska Airlines Customer Support — MCP Server

Exposes 6 tools via FastMCP that an AI agent can call to assist customers:
  - lookup_passenger      : find a passenger by email or confirmation code
  - check_flight_status   : get real-time flight status and gate info
  - change_seat           : update a passenger's seat assignment
  - cancel_booking        : cancel a booking with automatic refund calculation
  - check_baggage_policy  : return bag allowance and fees for a cabin class
  - get_loyalty_points    : return Mileage Plan points and membership tier

Database: MySQL (alaska_airline), credentials loaded from .env
"""

import os
from datetime import datetime
import mysql.connector
from dotenv import load_dotenv
from fastmcp import FastMCP

# Load environment variables from .env so credentials stay out of source code
load_dotenv()

# ---------------------------------------------------------------------------
# DB_CONFIG bundles connection params read from .env into a single dict.
# mysql.connector.connect() requires a dict — it cannot read .env directly.
# Using 127.0.0.1 (TCP) instead of "localhost" avoids Unix socket resolution
# issues when multiple MySQL installations exist on the same machine.
# ---------------------------------------------------------------------------
DB_CONFIG = {
    "host":     os.getenv("MYSQL_HOST",     "127.0.0.1"),  # TCP, not socket
    "port":     int(os.getenv("MYSQL_PORT", "3306")),
    "user":     os.getenv("MYSQL_USER",     "root"),
    "password": os.getenv("MYSQL_PASSWORD", ""),
    "database": "alaska_airline",
}


def get_db():
    """Open and return a new MySQL connection using DB_CONFIG."""
    return mysql.connector.connect(**DB_CONFIG)


def _row(cursor, row):
    """
    Convert a raw row tuple into a dict keyed by column name.
    mysql.connector returns plain tuples; this makes fields accessible
    by name (e.g. row["email"]) instead of fragile index positions.
    Returns None if the row itself is None (i.e. no record found).
    """
    if row is None:
        return None
    return dict(zip((col[0] for col in cursor.description), row))


# ---------------------------------------------------------------------------
# FastMCP instance — each @mcp.tool() decorated function below is
# automatically registered and exposed as a callable MCP tool.
# ---------------------------------------------------------------------------
mcp = FastMCP("Alaska Airlines Customer Support")


@mcp.tool()
def lookup_passenger(email: str = "", confirmation_code: str = "") -> dict:
    """
    Look up a passenger by email or confirmation code.
    At least one argument must be supplied.
    Email is lowercased and confirmation code is uppercased before querying
    so lookups are case-insensitive from the caller's perspective.
    """
    if not email and not confirmation_code:
        return {"error": "Provide at least one of: email, confirmation_code"}

    conn = get_db()
    cur = conn.cursor()
    try:
        if email:
            # Normalize to lowercase to match how emails are stored
            cur.execute(
                "SELECT * FROM passengers WHERE email = %s",
                (email.strip().lower(),)
            )
        else:
            # Confirmation codes are stored in uppercase (e.g. "AS1001")
            cur.execute(
                "SELECT * FROM passengers WHERE confirmation_code = %s",
                (confirmation_code.strip().upper(),)
            )
        row = _row(cur, cur.fetchone())
    finally:
        # Always close cursor and connection, even if the query raises
        cur.close(); conn.close()

    if not row:
        return {"error": "Passenger not found"}

    return {
        "id":                   row["id"],
        "name":                 row["name"],
        "email":                row["email"],
        "confirmation_code":    row["confirmation_code"],
        "mileage_plan_points":  row["mileage_plan_points"],
        "seat":                 row["seat"],
    }


@mcp.tool()
def check_flight_status(flight_number: str) -> dict:
    """
    Return the current status of a flight (on-time / delayed / cancelled),
    along with gate and departure time.
    Flight numbers are uppercased before querying (e.g. "as100" → "AS100").
    """
    if not flight_number:
        return {"error": "flight_number is required"}

    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT * FROM flights WHERE flight_number = %s",
            (flight_number.strip().upper(),)
        )
        row = _row(cur, cur.fetchone())
    finally:
        cur.close(); conn.close()

    if not row:
        return {"error": f"Flight '{flight_number}' not found"}

    return {
        "flight_number":  row["flight_number"],
        "origin":         row["origin"],
        "destination":    row["destination"],
        # departure_time is a datetime object from MySQL; stringify for JSON
        "departure_time": str(row["departure_time"]),
        "status":         row["status"],
        "gate":           row["gate"],
    }


@mcp.tool()
def change_seat(passenger_id: int, new_seat: str) -> dict:
    """
    Update a passenger's seat assignment.
    Fetches the current seat first so we can include it in the response
    as confirmation of what changed (old_seat → new_seat).
    """
    if not new_seat or not new_seat.strip():
        return {"error": "new_seat is required"}

    # Normalize seat format to uppercase (e.g. "12a" → "12A")
    new_seat = new_seat.strip().upper()

    conn = get_db()
    cur = conn.cursor()
    try:
        # Read current seat before updating so we can return it in the response
        cur.execute(
            "SELECT id, name, seat FROM passengers WHERE id = %s",
            (passenger_id,)
        )
        passenger = _row(cur, cur.fetchone())
        if not passenger:
            return {"error": f"Passenger {passenger_id} not found"}

        old_seat = passenger["seat"]

        cur.execute(
            "UPDATE passengers SET seat = %s WHERE id = %s",
            (new_seat, passenger_id)
        )
        conn.commit()  # Persist the seat change
    finally:
        cur.close(); conn.close()

    return {
        "success":      True,
        "passenger_id": passenger_id,
        "name":         passenger["name"],
        "old_seat":     old_seat,
        "new_seat":     new_seat,
    }

@mcp.tool()
def cancel_booking(booking_id: int, passenger_email: str) -> dict:
    """
    Cancel a booking WITH verification.
    Requires passenger email to prevent unauthorized cancellations.
    
    Refund is calculated based on Alaska Airlines policy:
      - Flight already cancelled by airline  → 100% refund
      - Customer cancels > 24 h before departure → 100% refund
      - Customer cancels ≤ 24 h before departure → 50% refund
    """
    # SECURITY: Verify passenger is verified before proceeding
    if passenger_email not in _session_verified_passenger:
        return {
            "error": "Security check failed",
            "require_verification": True,
            "message": "Must verify passenger identity first. Use verify_and_track_passenger() with their email."
        }
    
    # Proceed with cancellation logic
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT b.id, b.passenger_id, b.flight_number, b.booking_status, b.ticket_price,
                   f.status AS flight_status, f.departure_time,
                   p.name  AS passenger_name
            FROM   bookings b
            JOIN   flights   f ON b.flight_number = f.flight_number
            JOIN   passengers p ON b.passenger_id = p.id
            WHERE  b.id = %s
        """, (booking_id,))
        booking = _row(cur, cur.fetchone())

        if not booking:
            return {"error": f"Booking {booking_id} not found"}
        if booking["booking_status"] == "cancelled":
            return {"error": "Booking is already cancelled"}
        if booking["booking_status"] == "completed":
            return {"error": "Cannot cancel a completed booking"}

        ticket_price   = float(booking["ticket_price"])
        departure_time = booking["departure_time"]

        if isinstance(departure_time, str):
            departure_time = datetime.strptime(departure_time, "%Y-%m-%d %H:%M:%S")

        hours_left = (departure_time - datetime.now()).total_seconds() / 3600

        if booking["flight_status"] == "cancelled":
            refund_amount = ticket_price
            refund_reason = "Full refund — flight cancelled by airline"
        elif hours_left > 24:
            refund_amount = ticket_price
            refund_reason = "Full refund — cancelled more than 24 hours before departure"
        else:
            refund_amount = round(ticket_price * 0.5, 2)
            refund_reason = "50% refund — cancelled within 24 hours of departure"

        cur.execute(
            "UPDATE bookings SET booking_status = 'cancelled' WHERE id = %s",
            (booking_id,)
        )
        conn.commit()
    finally:
        cur.close(); conn.close()

    return {
        "success":        True,
        "booking_id":     booking_id,
        "passenger_name": booking["passenger_name"],
        "flight_number":  booking["flight_number"],
        "ticket_price":   ticket_price,
        "refund_amount":  refund_amount,
        "refund_reason":  refund_reason,
    }


@mcp.tool()
def check_baggage_policy(cabin_class: str) -> dict:
    """
    Return the baggage allowance and extra bag fee for a given cabin class.
    Valid cabin classes: first, business, premium, economy.
    Input is lowercased so "Economy" and "ECONOMY" both work.
    """
    if not cabin_class:
        return {"error": "cabin_class is required"}

    cabin_class = cabin_class.strip().lower()

    # Validate against known classes before hitting the DB
    valid = {"first", "business", "premium", "economy"}
    if cabin_class not in valid:
        return {"error": f"Invalid cabin class '{cabin_class}'. Valid options: {', '.join(sorted(valid))}"}

    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT * FROM baggage_policy WHERE cabin_class = %s",
            (cabin_class,)
        )
        row = _row(cur, cur.fetchone())
    finally:
        cur.close(); conn.close()

    if not row:
        return {"error": f"No policy found for '{cabin_class}'"}

    return {
        "cabin_class":    row["cabin_class"],
        "free_bags":      row["free_bags"],
        "max_weight_lbs": row["max_weight_lbs"],
        # DECIMAL from MySQL comes back as Decimal type; cast to float for JSON
        "extra_bag_fee":  float(row["extra_bag_fee"]),
    }


@mcp.tool()
def get_loyalty_points(passenger_id: int) -> dict:
    """
    Return a passenger's Mileage Plan points and their current membership tier.
    Tier thresholds mirror Alaska Airlines' Mileage Plan program:
      Member < 10,000 < MVP < 25,000 < MVP Gold < 50,000 < MVP Gold 75K
    """
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, name, email, mileage_plan_points FROM passengers WHERE id = %s",
            (passenger_id,)
        )
        row = _row(cur, cur.fetchone())
    finally:
        cur.close(); conn.close()

    if not row:
        return {"error": f"Passenger {passenger_id} not found"}

    points = row["mileage_plan_points"]

    # Determine membership tier based on accumulated points
    if points >= 50000:
        tier = "MVP Gold 75K"
    elif points >= 25000:
        tier = "MVP Gold"
    elif points >= 10000:
        tier = "MVP"
    else:
        tier = "Member"  # Base tier with no minimum points requirement

    return {
        "passenger_id":        row["id"],
        "name":                row["name"],
        "email":               row["email"],
        "mileage_plan_points": points,
        "tier":                tier,
    }


@mcp.tool()
def send_email_confirmation(passenger_email: str, action: str, details: str) -> dict:
    """
    Simulate sending an email confirmation for actions taken by the agent.
    Useful for: seat changes, cancellations, rebookings, refunds.
    In production, this would integrate with an email service.
    """
    if not passenger_email or not action:
        return {"error": "passenger_email and action are required"}

    # Log the simulated email (in real usage, send via SMTP/SendGrid/etc)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    return {
        "success": True,
        "email_sent_to": passenger_email,
        "action": action,
        "timestamp": timestamp,
        "details": details,
        "note": "Simulated email (fake data mode)"
    }


@mcp.tool()
def generate_itinerary(booking_id: int) -> dict:
    """
    Generate a formatted itinerary/receipt for a booking using fake data.
    Returns itinerary details that could be converted to PDF later.
    """
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT b.id, b.flight_number, b.ticket_price,
                   f.origin, f.destination, f.departure_time, f.status,
                   p.name, p.email, p.seat, p.confirmation_code
            FROM   bookings b
            JOIN   flights f ON b.flight_number = f.flight_number
            JOIN   passengers p ON b.passenger_id = p.id
            WHERE  b.id = %s
        """, (booking_id,))
        booking = _row(cur, cur.fetchone())
    finally:
        cur.close(); conn.close()

    if not booking:
        return {"error": f"Booking {booking_id} not found"}

    return {
        "success": True,
        "booking_id": booking_id,
        "passenger_name": booking["name"],
        "confirmation_code": booking["confirmation_code"],
        "flight_number": booking["flight_number"],
        "route": f"{booking['origin']} → {booking['destination']}",
        "departure_time": str(booking["departure_time"]),
        "seat": booking["seat"],
        "ticket_price": float(booking["ticket_price"]),
        "status": booking["status"],
        "document_format": "Can be rendered as PDF/email body",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }

_session_verified_passenger = {}

@mcp.tool()
def verify_and_track_passenger(email: str) -> dict:
    """
    Before ANY sensitive operation, verify passenger identity.
    Use this as a mandatory first step.
    """
    result = lookup_passenger(email=email)
    
    if "error" in result:
        return {
            "success": False,
            "error": result["error"],
            "action_required": "Ask customer for email or confirmation code"
        }
    
    # Track this passenger for audit trail
    _session_verified_passenger[email] = {
        "passenger_id": result["id"],
        "name": result["name"],
        "verified_at": datetime.now().isoformat()
    }
    
    return {
        "success": True,
        "passenger_verified": True,
        "passenger_id": result["id"],
        "name": result["name"],
        "message": f"✓ Verified {result['name']}. Safe to proceed with account operations."
    }




if __name__ == "__main__":
    # Start the MCP server — FastMCP handles the transport layer
    mcp.run()
