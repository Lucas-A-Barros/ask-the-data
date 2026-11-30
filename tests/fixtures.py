"""Small hand-made data whose totals are easy to check by eye.

October 2026 in this data:
  revenue: contingency 1000 (one placement of 800 + one retainer of 200),
           staffing 200, RPO 50  -> total 1250
  placements: 1 (the retainer is revenue but not a placement)
  roles opened: 5, of which 1 is a guarantee -> 4 new roles
  new clients: Acme (first ever role, opens 3 at once)
September 2026 has some rows too, so tests can prove the date window works:
  revenue: contingency 500, staffing 100 (70 + 30 for a month billed in
           October), RPO 40 -> total 640
"""

from datetime import date

from askdata.store import DuckDBEngine

ROLES_COLUMNS = ["role_id", "client", "role_title", "service_type", "request_date",
                 "status", "expected_payout_usd", "is_guarantee", "new_or_reactivated"]
ROLES = [
    ("R1", "Borealis", "Accountant", "contingency", date(2025, 3, 10), "Fulfilled", 9000.0, False, "New"),
    ("R2", "Borealis", "Controller", "contingency", date(2026, 9, 15), "Open", 12000.0, False, "Reactivated"),
    ("R3", "Acme", "Data Engineer", "contingency", date(2026, 10, 5), "Open", 15000.0, False, "New"),
    ("R4", "Acme", "Analyst", "contingency", date(2026, 10, 5), "Open", 8000.0, False, "New"),
    ("R5", "Acme", "Designer", "contingency", date(2026, 10, 20), "Open", 7000.0, False, "New"),
    ("R6", "Borealis", "Bookkeeper", "contingency", date(2026, 10, 12), "Open", 5000.0, False, "Reactivated"),
    ("R7", "Borealis", "Accountant (replacement)", "contingency", date(2026, 10, 14), "Open", 0.0, True, "Reactivated"),
]

PLACEMENTS_COLUMNS = ["placement_id", "role_id_fk", "client", "closed_date", "usd_revenue",
                      "is_retainer", "is_placement_event", "candidate_role", "account_manager"]
PLACEMENTS = [
    ("P1", "R1", "Borealis", date(2025, 4, 20), 9000.0, False, True, "Accountant", "ana"),
    ("P2", "R2", "Borealis", date(2026, 9, 28), 500.0, False, True, "Controller", "ana"),
    ("P3", "R3", "Acme", date(2026, 10, 22), 800.0, False, True, "Data Engineer", "bruno"),
    ("P4", "R4", "Acme", date(2026, 10, 6), 200.0, True, False, "Analyst", "bruno"),
]

STAFFING_COLUMNS = ["staffing_month_id", "client", "contractor_name", "month", "year", "bill_start", "profit"]
STAFFING = [
    ("S1", "Cobalt", "Contractor One", 9, 2026, date(2026, 9, 1), 70.0),
    ("S2", "Cobalt", "Contractor One", 10, 2026, date(2026, 10, 1), 120.0),
    ("S3", "Cobalt", "Contractor Two", 10, 2026, date(2026, 10, 1), 80.0),
    # Worked in September, billing period starts in October: it counts in September.
    ("S4", "Cobalt", "Contractor Three", 9, 2026, date(2026, 10, 2), 30.0),
]

RPO_COLUMNS = ["rpo_month_id", "client", "month", "year", "monthly_fee_usd"]
RPO = [
    ("M1", "Dune", 9, 2026, 40.0),
    ("M2", "Dune", 10, 2026, 50.0),
]

CLIENTS_COLUMNS = ["client_name", "region", "acquisition_channel"]
CLIENTS = [
    ("Acme", "US", "Inbound"),
    ("Borealis", "US", "Referral"),
    ("Cobalt", "Canada", "Outbound"),
    ("Dune", "US", "Inbound"),
]


TRACKER_COLUMNS = ["tab_month", "status", "client", "role_title", "candidate", "revenue_usd",
                   "talent_partner", "close_date"]
TRACKER = [
    # October's tab: 1,200 pending + 800 in final stages = 2,000 confirmed final stages
    (date(2026, 10, 1), "Pending Offer", "Acme", "Analyst", "Candidate A", 1200.0, "bruno", None),
    (date(2026, 10, 1), "Final Stages", "Borealis", "Bookkeeper", "Candidate B", 800.0, "ana", None),
    (date(2026, 10, 1), "Already Started", "Acme", "Data Engineer", "Candidate C", 800.0, "bruno", date(2026, 10, 22)),
    (date(2026, 10, 1), "Dead", "Borealis", "Bookkeeper", "Candidate D", 300.0, "ana", None),
    # November's tab
    (date(2026, 11, 1), "Pending Offer", "Acme", "Designer", "Candidate E", 700.0, "bruno", None),
]


def tiny_engine() -> DuckDBEngine:
    engine = DuckDBEngine()
    engine.load_table("roles", ROLES_COLUMNS, ROLES)
    engine.load_table("placements", PLACEMENTS_COLUMNS, PLACEMENTS)
    engine.load_table("staffing_months", STAFFING_COLUMNS, STAFFING)
    engine.load_table("rpo_months", RPO_COLUMNS, RPO)
    engine.load_table("clients", CLIENTS_COLUMNS, CLIENTS)
    engine.load_table("month_tracker", TRACKER_COLUMNS, TRACKER)
    engine.load_table("internal_clients", ["client"], [])
    return engine
