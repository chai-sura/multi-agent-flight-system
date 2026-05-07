"""
Alaska Airlines Loyalty Service — MCP Server
Exposes tools for Mileage Plan and benefits queries.
"""

import os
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

mcp = FastMCP("Alaska Airlines Loyalty Service")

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
def get_loyalty_points(passenger_id: int) -> dict:
    """
    Return a passenger's Mileage Plan points and membership tier.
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

    if points >= 50000:
        tier = "MVP Gold 75K"
    elif points >= 25000:
        tier = "MVP Gold"
    elif points >= 10000:
        tier = "MVP"
    else:
        tier = "Member"

    return {
        "passenger_id":        row["id"],
        "name":                row["name"],
        "email":               row["email"],
        "mileage_plan_points": points,
        "tier":                tier,
    }

@mcp.tool()
def check_baggage_policy(cabin_class: str) -> dict:
    """
    Return baggage allowance and fees for a cabin class.
    """
    if not cabin_class:
        return {"error": "cabin_class is required"}

    cabin_class = cabin_class.strip().lower()

    valid = {"first", "business", "premium", "economy"}
    if cabin_class not in valid:
        return {"error": f"Invalid cabin class '{cabin_class}'. Valid: {', '.join(sorted(valid))}"}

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
        "extra_bag_fee":  float(row["extra_bag_fee"]),
    }

if __name__ == "__main__":
    import sys
    # Suppress FastMCP startup banner
    sys.stderr = open("/dev/null", "w")
    mcp.run()