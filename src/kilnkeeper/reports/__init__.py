"""Read-only reports: utilisation, revenue, pieces, kilns, members.

Reports never mutate, need no actor and write no audit rows, so they
are safe to run from cron against the live database. Every payload
echoes its period and generation time so a saved report stays
self-describing.
"""
