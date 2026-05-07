"""
Alaska Airlines Flight Information Server — MCP Server
Exposes tools for flight status and schedule queries.
"""

import os
from datetime import datetime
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

mcp = FastMCP("Alaska Airlines Flight Service")

@mcp.tool()
def check_flight_status(flight_number: str) -> dict:
    """
    Return the current status of a flight (on-time / delayed / cancelled),
    along with gate and departure time.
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
        "departure_time": str(row["departure_time"]),
        "status":         row["status"],
        "gate":           row["gate"],
    }

if __name__ == "__main__":
    import sys
    # Suppress FastMCP startup banner
    sys.stderr = open("/dev/null", "w")
    mcp.run()