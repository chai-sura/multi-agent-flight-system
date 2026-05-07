"""
Alaska Airlines Booking Service — MCP Server
Exposes tools for managing bookings, seats, and passenger verification.
"""

import os
from datetime import datetime
import sys
import mysql.connector
from dotenv import load_dotenv
from fastmcp import FastMCP

load_dotenv()

DB_CONFIG = {
    "host":     os.getenv("MYSQL_HOST",     "127.0.0.1"),
    "port":     int(os.getenv("MYSQL_PORT", "3306")),
    "user":     os.getenv("MYSQL_USER",     "root"),
    "password": os.getenv("MYSQL_PASSWORD", ""),
    "database": "alaska_airline",
}

def get_db():
    return mysql.connector.connect(**DB_CONFIG)

def _row(cursor, row):
    if row is None:
        return None
    return dict(zip((col[0] for col in cursor.description), row))

mcp = FastMCP("Alaska Airlines Booking Service")

_session_verified_passenger = {}

@mcp.tool()
def lookup_passenger(email: str = "", confirmation_code: str = "") -> dict:
    """
    Look up a passenger by email or confirmation code.
    """
    if not email and not confirmation_code:
        return {"error": "Provide at least one of: email, confirmation_code"}

    conn = get_db()
    cur = conn.cursor()
    try:
        if email:
            cur.execute(
                "SELECT * FROM passengers WHERE email = %s",
                (email.strip().lower(),)
            )
        else:
            cur.execute(
                "SELECT * FROM passengers WHERE confirmation_code = %s",
                (confirmation_code.strip().upper(),)
            )
        row = _row(cur, cur.fetchone())
    finally:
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
def verify_and_track_passenger(email: str) -> dict:
    """
    Verify passenger identity before sensitive operations.
    """
    result = lookup_passenger(email=email)
    
    if "error" in result:
        return {
            "success": False,
            "error": result["error"],
            "action_required": "Ask customer for email or confirmation code"
        }
    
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

@mcp.tool()
def change_seat(passenger_id: int, new_seat: str) -> dict:
    """
    Update a passenger's seat assignment.
    """
    if not new_seat or not new_seat.strip():
        return {"error": "new_seat is required"}

    new_seat = new_seat.strip().upper()

    conn = get_db()
    cur = conn.cursor()
    try:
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
        conn.commit()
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
    Cancel a booking WITH verification. Requires passenger email.
    """
    if passenger_email not in _session_verified_passenger:
        return {
            "error": "Security check failed",
            "require_verification": True,
            "message": "Must verify passenger identity first."
        }
    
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
def generate_itinerary(booking_id: int) -> dict:
    """
    Generate a formatted itinerary/receipt for a booking.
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
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }

@mcp.tool()
def send_email_confirmation(passenger_email: str, action: str, details: str) -> dict:
    """
    Simulate sending email confirmation for booking actions.
    """
    if not passenger_email or not action:
        return {"error": "passenger_email and action are required"}

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    return {
        "success": True,
        "email_sent_to": passenger_email,
        "action": action,
        "timestamp": timestamp,
        "details": details,
        "note": "Simulated email (fake data mode)"
    }

if __name__ == "__main__":
    sys.stderr = open("/dev/null", "w")
    mcp.run()