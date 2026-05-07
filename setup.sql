-- ============================================================
--  Alaska Airlines Customer Support — Database Setup
--  Run this in MySQL Workbench or: mysql -u root -p < setup.sql
-- ============================================================

CREATE DATABASE IF NOT EXISTS alaska_airline;
USE alaska_airline;

-- ------------------------------------------------------------
-- Tables
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS passengers (
    id                  INT AUTO_INCREMENT PRIMARY KEY,
    name                VARCHAR(255) NOT NULL,
    email               VARCHAR(255) UNIQUE NOT NULL,
    confirmation_code   VARCHAR(50)  UNIQUE NOT NULL,
    mileage_plan_points INT          DEFAULT 0,
    seat                VARCHAR(10)
);

CREATE TABLE IF NOT EXISTS flights (
    flight_number  VARCHAR(20) PRIMARY KEY,
    origin         VARCHAR(10) NOT NULL,
    destination    VARCHAR(10) NOT NULL,
    departure_time DATETIME    NOT NULL,
    status         ENUM('on-time', 'delayed', 'cancelled') NOT NULL,
    gate           VARCHAR(20)
);

CREATE TABLE IF NOT EXISTS bookings (
    id             INT AUTO_INCREMENT PRIMARY KEY,
    passenger_id   INT           NOT NULL,
    flight_number  VARCHAR(20)   NOT NULL,
    booking_status ENUM('confirmed', 'cancelled', 'completed') NOT NULL,
    ticket_price   DECIMAL(10,2) NOT NULL,
    FOREIGN KEY (passenger_id)  REFERENCES passengers(id),
    FOREIGN KEY (flight_number) REFERENCES flights(flight_number)
);

CREATE TABLE IF NOT EXISTS baggage_policy (
    cabin_class    VARCHAR(20)   PRIMARY KEY,
    free_bags      INT           NOT NULL,
    max_weight_lbs INT           NOT NULL,
    extra_bag_fee  DECIMAL(10,2) NOT NULL
);

-- ------------------------------------------------------------
-- Seed Data
-- ------------------------------------------------------------

INSERT INTO passengers (name, email, confirmation_code, mileage_plan_points, seat) VALUES
    ('Alice Johnson', 'alice@example.com', 'AS1001', 15200, '12A'),
    ('Bob Smith',     'bob@example.com',   'AS1002', 3400,  '7C'),
    ('Carol White',   'carol@example.com', 'AS1003', 0,     '22F');

INSERT INTO flights (flight_number, origin, destination, departure_time, status, gate) VALUES
    ('AS100', 'SEA', 'LAX', '2026-04-06 08:00:00', 'on-time',   'C12'),
    ('AS200', 'LAX', 'SFO', '2026-04-06 11:30:00', 'delayed',   'B5'),
    ('AS300', 'SEA', 'ANC', '2026-04-06 14:00:00', 'cancelled', 'D3');

INSERT INTO bookings (passenger_id, flight_number, booking_status, ticket_price) VALUES
    (1, 'AS100', 'confirmed',  349.99),
    (2, 'AS200', 'confirmed',  199.00),
    (3, 'AS300', 'confirmed',  289.50),
    (1, 'AS300', 'cancelled',  150.00);

INSERT INTO baggage_policy (cabin_class, free_bags, max_weight_lbs, extra_bag_fee) VALUES
    ('first',    2, 70, 0.00),
    ('business', 2, 50, 0.00),
    ('premium',  1, 50, 30.00),
    ('economy',  0, 50, 35.00);

-- ------------------------------------------------------------
-- Verify
-- ------------------------------------------------------------

SELECT 'passengers'    AS tbl, COUNT(*) AS num_rows FROM passengers    UNION ALL
SELECT 'flights',               COUNT(*)         FROM flights        UNION ALL
SELECT 'bookings',              COUNT(*)         FROM bookings       UNION ALL
SELECT 'baggage_policy',        COUNT(*)         FROM baggage_policy;


select * from passengers;
select * from flights;
select * from bookings;
select * from baggage_policy;