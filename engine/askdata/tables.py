"""The shapes of the flat tables every profile must provide.

The spreadsheet tables (roles, placements, staffing_months, rpo_months,
clients) keep the spreadsheet's own headers. The month tracker's tab headers
are not usable names, so its shape is fixed here, as are the three tables
that come from databases: the private profile builds them with SQL
extracts, and the public demo generates synthetic rows of the same shape.
The metrics can then run on either without knowing which one it is.
"""

SHEET_TABLE_COLUMNS = {
    # one row per candidate on a month's tracker tab; tab_month is the first day of that month
    "month_tracker": ["tab_month", "status", "client", "role_title", "candidate", "revenue_usd",
                      "talent_partner", "close_date"],
}

# Tables built from the profile itself, not from a source.
PROFILE_TABLE_COLUMNS = {
    "internal_clients": ["client"],  # the company's own hiring, listed apart from client roles
}

EXTRACT_COLUMNS = {
    # one row per role: what the pipeline figures need
    "role_pipeline": ["role_id", "client", "role_title", "service_type", "status_group", "recruiting_status",
                      "requested_date", "fee_potential_usd", "final_stage_candidates", "vacancies_open"],
    # one row per candidate pipeline event, to rebuild figures as of a past date
    "stage_events": ["journey_id", "role_id", "client", "occurred_at", "event_type", "stage_name", "is_final_stage"],
    # one row per client touch (and its response) from the client lifecycle system
    "client_touches": ["touch_id", "client", "logged_at", "response_type", "responded_on", "roles_opened"],
}
