"""Synthetic data for the public demo: the same tables as the private profile, invented values.

Nothing here is read from real data: names come from the word lists below and
every distribution is a round number chosen by hand. The tables have the
columns the shared metrics use, so every metric runs on them unchanged.

Run:  python -m uv run python profiles/demo/generate.py
      (writes profiles/demo/evals/golden.yaml from the generated rows)
"""

import random
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

from askdata.tables import EXTRACT_COLUMNS, PROFILE_TABLE_COLUMNS, SHEET_TABLE_COLUMNS
from askdata.tools import most_recent_friday, quarter_start, week_bounds

TODAY = date(2026, 11, 29)
LIFECYCLE_START = date(2026, 10, 1)  # touches start after the client lifecycle system launches

PREFIXES = ["Alder", "Brightwater", "Cinder", "Driftwood", "Ember", "Fernhill", "Granite", "Harborview", "Ironleaf",
            "Juniper", "Kestrel", "Lumen", "Mossgate", "Northfield", "Oakhaven", "Pinecrest", "Quillon", "Redfern",
            "Silverbirch", "Tidewell", "Umberly", "Vantor", "Willowmere", "Yarrow", "Zephyrine", "Ashcombe",
            "Bramblewood", "Coldspring", "Duskmoor", "Elmstead"]
SUFFIXES = ["Analytics", "Logistics", "Health", "Labs", "Foods", "Capital", "Robotics", "Studios", "Energy",
            "Software", "Supply", "Learning"]
REGIONS, REGION_WEIGHTS = ["US", "Canada", "UK"], [7, 2, 1]
CHANNELS = ["Inbound", "Referral", "Outbound", "Partner", "Events"]
TALENT_PARTNERS = ["Talent Partner A", "Talent Partner B", "Talent Partner C", "Talent Partner D"]
FIRST_YEAR_WEIGHTS = {2022: 1, 2023: 2, 2024: 3, 2025: 5, 2026: 5}  # the business grows every year
ROLES_PER_CLIENT, ROLES_WEIGHTS = [1, 2, 3, 4, 6, 10, 22, 30], [40, 25, 15, 6, 5, 4, 3, 2]
# title -> what the person will do, for the role description
TITLES = {
    "Data Engineer": "build and run the data pipelines behind reporting",
    "Data Analyst": "turn sales and operations data into weekly dashboards",
    "Analytics Engineer": "model raw data into clean tables for the analytics team",
    "Machine Learning Engineer": "ship forecasting models into production",
    "Backend Developer": "design APIs and services for the core product",
    "Frontend Developer": "build the customer-facing web app",
    "QA Engineer": "automate tests across the release pipeline",
    "DevOps Engineer": "keep cloud infrastructure reliable and cheap",
    "Accountant": "close the books each month and prepare reconciliations",
    "Financial Analyst": "build budgets and forecasts with the finance lead",
    "Bookkeeper": "keep payables, receivables and payroll records current",
    "Customer Success Manager": "onboard new accounts and keep renewals on track",
    "Sales Development Representative": "book first meetings with qualified leads",
    "Product Designer": "design flows from research to final screens",
    "Executive Assistant": "run the CEO's calendar, travel and board materials",
    "Marketing Coordinator": "plan campaigns and report on their results",
}
EXTRA_SENTENCES = ["The team works in US hours, fully remote.", "Fluent English is required.",
                   "The role reports to the head of the department.", ""]


def _between(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, max((end - start).days, 0)))


def _month_starts(first: date, last: date) -> list[date]:
    months, month = [], first.replace(day=1)
    while month <= last:
        months.append(month)
        month = (month + timedelta(days=32)).replace(day=1)
    return months


def _clients(rng: random.Random, today: date) -> list[tuple]:
    names = rng.sample([f"{p} {s}" for p in PREFIXES for s in SUFFIXES], 120)
    years = rng.choices(list(FIRST_YEAR_WEIGHTS), weights=list(FIRST_YEAR_WEIGHTS.values()), k=len(names))
    clients = []
    for name, year in zip(names, years):
        first = _between(rng, date(year, 1, 1), min(date(year, 12, 31), today - timedelta(days=1)))
        clients.append((name, rng.choices(REGIONS, REGION_WEIGHTS)[0], rng.choice(CHANNELS), first))
    return clients


def _roles(rng: random.Random, clients: list[tuple], today: date) -> list[tuple]:
    roles = []
    for client, _, _, first in clients:
        known_before = rng.random() < 0.1  # worked with us before the records start
        for i in range(rng.choices(ROLES_PER_CLIENT, ROLES_WEIGHTS)[0]):
            requested = first if i == 0 or rng.random() < 0.3 else _between(rng, first, today)
            guarantee = i > 0 and rng.random() < 0.07  # about 5% of all roles: only a repeat role can be a replacement
            title = rng.choice(list(TITLES))
            age = (today - requested).days
            status = "Open" if age <= 120 else rng.choice(["Cancelled", "On Hold"])
            description = " ".join(filter(None, [
                f"{client} is hiring a {title} to {TITLES[title]}.",
                f"The ideal person has {rng.randint(2, 8)} years of experience in a similar role.",
                rng.choice(EXTRA_SENTENCES)]))
            roles.append([
                f"DR{len(roles) + 1:04d}", client, f"{title} (replacement)" if guarantee else title,
                "staffing" if rng.random() < 0.1 else "contingency", requested, status,
                0.0 if guarantee else float(rng.randint(60, 300) * 100), guarantee,
                "Reactivated" if known_before or requested != first else "New", description])
    return roles


def _placements(rng: random.Random, roles: list[list], today: date) -> list[tuple]:
    placements = []
    for role in roles:
        role_id, client, title, service, requested, _, payout, guarantee = role[:8]
        if service != "contingency" or guarantee:
            continue
        if rng.random() < 0.05:  # a retainer: revenue, not a placement
            closed = requested + timedelta(days=rng.randint(3, 10))
            if closed <= today:
                placements.append((f"DP{len(placements) + 1:04d}", role_id, client, closed,
                                   float(rng.randint(15, 30) * 100), True, False, title, rng.choice(TALENT_PARTNERS)))
        if rng.random() < 0.18:
            closed = requested + timedelta(days=rng.randint(20, 90))
            if closed <= today:
                placements.append((f"DP{len(placements) + 1:04d}", role_id, client, closed, payout, False, True,
                                   title, rng.choice(TALENT_PARTNERS)))
                role[5] = "Fulfilled"
    return placements


def _staffing(rng: random.Random, clients: list[tuple], today: date) -> list[tuple]:
    hosts = rng.sample([c[0] for c in clients if c[3] < date(2025, 1, 1)], 6)
    rows = []
    for n in range(1, 16):
        client, start = rng.choice(hosts), _between(rng, date(2023, 1, 1), date(2026, 9, 1))
        months = _month_starts(start, today)[:rng.randint(4, 24)]
        profit = float(rng.randint(15, 40) * 100)
        for month in months:
            rows.append((f"DS{len(rows) + 1:04d}", client, f"Contractor {n:02d}", month.month, month.year, month,
                         profit))
    return rows


def _rpo(rng: random.Random, clients: list[tuple], today: date) -> list[tuple]:
    rows = []
    for client in rng.sample([c[0] for c in clients if c[3] < date(2025, 6, 1)], 3):
        fee = float(rng.randint(8, 15) * 1000)
        for month in _month_starts(_between(rng, date(2024, 1, 1), date(2026, 3, 1)), today):
            rows.append((f"DM{len(rows) + 1:04d}", client, month.month, month.year, fee))
    return rows


def _pipeline_and_events(rng: random.Random, roles: list[list], placements: list[tuple]) -> tuple[list, list]:
    groups = {"Fulfilled": ("Hired", "fulfilled"), "Open": ("Open", "active"),
              "Cancelled": ("Closed", "cancelled"), "On Hold": ("On Hold", "paused")}
    closes = {p[1]: p[3] for p in placements if p[6]}
    pipeline, events = [], []
    for role in roles:
        role_id, client, title, service, requested, status, payout = role[:7]
        finalists = rng.randint(0, 2) if status == "Open" else 0
        pipeline.append((role_id, client, title, service, *groups[status], requested, payout, finalists,
                         1 if status == "Open" else 0))
        if role_id in closes:
            closed = closes[role_id]
            journey = f"DJ{len(events) + 1:05d}"
            for day, event, stage, final in [(requested + (closed - requested) / 2, "stage_changed", "Interview", False),
                                             (closed - timedelta(days=3), "offer_sent", "Offer", True),
                                             (closed, "offer_accepted", "Offer", True)]:
                events.append((journey, role_id, client, datetime(day.year, day.month, day.day, 15), event, stage,
                               final))
    return pipeline, events


def _touches(rng: random.Random, clients: list[tuple], today: date) -> list[tuple]:
    touches = []
    for n in range(1, 151):
        logged = _between(rng, LIFECYCLE_START + timedelta(days=1), today)
        response, responded, opened = None, None, 0
        if rng.random() < 0.3:
            response = rng.choice(["replied", "not_hiring", "opened_role"])
            responded = min(logged + timedelta(days=rng.randint(1, 7)), today)
            opened = rng.randint(1, 2) if response == "opened_role" else 0
        touches.append((f"DT{n:04d}", rng.choice(clients)[0], datetime(logged.year, logged.month, logged.day, 13),
                        response, responded, opened))
    return touches


def _month_tracker(rng: random.Random, roles: list[list], placements: list[tuple], staffing: list[tuple],
                   today: date) -> list[tuple]:
    """This month's tab and the two before it, like the real tracker the report reads (no RPO)."""
    this_month = today.replace(day=1)
    tabs = [this_month]
    for _ in range(2):
        tabs.insert(0, (tabs[0] - timedelta(days=1)).replace(day=1))
    rows = []
    for tab in tabs:
        for p in placements:
            if (p[5] or p[6]) and p[3].replace(day=1) == tab:
                status = "Retainer" if p[5] else rng.choice(["Signed Contract", "Already Started"])
                rows.append((tab, status, p[2], p[7], f"Candidate {len(rows) + 1:03d}", p[4], p[8], p[3]))
        for s in staffing:
            if s[5] == tab:  # one row per contractor-month, dated the first of the month
                rows.append((tab, "Staffing - Current", s[1], "Contractor", s[2], s[6], None, s[5]))
    for role in roles:
        if role[5] == "Open" and role[3] == "contingency" and not role[7] and (today - role[4]).days <= 60:
            if rng.random() < 0.25:
                rows.append((this_month, rng.choice(["Final Stages", "Pending Offer", "Dead"]), role[1], role[2],
                             f"Candidate {len(rows) + 1:03d}", role[6], rng.choice(TALENT_PARTNERS), None))
    return rows


def generate(seed: int = 42, today: date = TODAY) -> dict[str, tuple[list[str], list[tuple]]]:
    """Every table the metrics read, as (columns, rows). The same seed gives the same data."""
    rng = random.Random(seed)
    clients = _clients(rng, today)
    roles = _roles(rng, clients, today)
    placements = _placements(rng, roles, today)
    staffing = _staffing(rng, clients, today)
    pipeline, events = _pipeline_and_events(rng, roles, placements)
    return {
        "roles": (["role_id", "client", "role_title", "service_type", "request_date", "status",
                   "expected_payout_usd", "is_guarantee", "new_or_reactivated", "description"],
                  [tuple(r) for r in roles]),
        "placements": (["placement_id", "role_id_fk", "client", "closed_date", "usd_revenue", "is_retainer",
                        "is_placement_event", "candidate_role", "account_manager"], placements),
        "staffing_months": (["staffing_month_id", "client", "contractor_name", "month", "year", "bill_start",
                             "profit"], staffing),
        "rpo_months": (["rpo_month_id", "client", "month", "year", "monthly_fee_usd"], _rpo(rng, clients, today)),
        "clients": (["client_name", "region", "acquisition_channel"], [c[:3] for c in clients]),
        "month_tracker": (SHEET_TABLE_COLUMNS["month_tracker"],
                          _month_tracker(rng, roles, placements, staffing, today)),
        "role_pipeline": (EXTRACT_COLUMNS["role_pipeline"], pipeline),
        "stage_events": (EXTRACT_COLUMNS["stage_events"], events),
        "client_touches": (EXTRACT_COLUMNS["client_touches"], _touches(rng, clients, today)),
        "internal_clients": (PROFILE_TABLE_COLUMNS["internal_clients"], []),  # the demo firm has no internal hiring
    }


# --- the golden set: the Monday figures, worked out in plain Python ---------------------------

def _rows(tables: dict, name: str) -> list[dict]:
    columns, rows = tables[name]
    return [dict(zip(columns, row)) for row in rows]


def _monday_figures(tables: dict, friday: date) -> list[dict]:
    """Five Monday-report figures for the week closed by friday, without the metric SQL."""
    roles, placements = _rows(tables, "roles"), _rows(tables, "placements")
    q_start, (monday, sunday) = quarter_start(friday), week_bounds(friday)

    def service_months(table: str, value: str) -> float:
        return sum(r[value] for r in _rows(tables, table) if q_start <= date(r["year"], r["month"], 1) <= friday)

    # The report's revenue: closes and retainers, and Staffing months, without RPO (the tracker has none).
    report_revenue = (sum(p["usd_revenue"] for p in placements
                          if (p["is_placement_event"] or p["is_retainer"]) and q_start <= p["closed_date"] <= friday)
                      + service_months("staffing_months", "profit"))
    first = {}
    for r in roles:
        first[r["client"]] = min(first.get(r["client"], r["request_date"]), r["request_date"])
    known_before = {r["client"] for r in roles
                    if r["request_date"] == first[r["client"]] and r["new_or_reactivated"] == "Reactivated"}
    new_clients = [c for c, d in first.items() if monday <= d <= sunday and c not in known_before]
    regular = [r for r in roles if not r["is_guarantee"]]
    label = friday.isoformat()

    def case(key, question, metric, args, pick, expected, tolerance):
        return {"id": f"{label}-{key}", "question": question, "metric": metric, "args": args, "pick": pick,
                "expected": expected, "tolerance_pct": tolerance,
                "note": "Worked out in Python from the generated rows, not with the metric SQL."}

    return [
        case("revenue-qtd", f"What is revenue for the quarter to date as of {label}?", "report_revenue",
             {"start": q_start, "end": friday}, {"match": {"status": "total"}, "field": "value"},
             round(report_revenue, 2), 2),
        case("new-clients", f"How many new clients did we get in the week ending {label}?", "new_clients",
             {"start": monday, "end": sunday}, {"count_rows": True}, len(new_clients), 0),
        case("new-roles", f"How many new roles were opened in the week ending {label}?", "new_roles",
             {"start": monday, "end": sunday}, {"field": "value"},
             sum(1 for r in regular if monday <= r["request_date"] <= sunday), 0),
        case("placements", f"How many placements closed in the week ending {label}?", "placements_count",
             {"start": monday, "end": sunday}, {"field": "value"},
             sum(1 for p in placements if p["is_placement_event"] and monday <= p["closed_date"] <= sunday), 0),
        case("reactivations-mtd", f"How many roles were reactivated this month as of {label}?", "reactivations",
             {"start": friday.replace(day=1), "end": friday}, {"count_rows": True},
             sum(1 for r in regular if r["new_or_reactivated"] == "Reactivated"
                 and friday.replace(day=1) <= r["request_date"] <= friday), 0),
    ]


class _NoAliases(yaml.SafeDumper):
    def ignore_aliases(self, data):  # write each date in full instead of &id001 references
        return True


def write_golden(tables: dict, path: Path, today: date = TODAY) -> None:
    """Golden cases for the last four Fridays, computed from the rows themselves."""
    last = most_recent_friday(today)
    cases = [c for weeks_back in range(3, -1, -1) for c in _monday_figures(tables, last - timedelta(weeks=weeks_back))]
    path.parent.mkdir(parents=True, exist_ok=True)
    header = "# Generated by profiles/demo/generate.py from the synthetic data. Do not edit by hand.\n"
    path.write_text(header + yaml.dump({"cases": cases}, Dumper=_NoAliases, sort_keys=False), encoding="utf-8")


if __name__ == "__main__":
    write_golden(generate(), Path(__file__).parent / "evals" / "golden.yaml")
