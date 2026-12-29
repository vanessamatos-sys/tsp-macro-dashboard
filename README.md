# TSP Macro Dashboard

Live: https://vanessamatos-sys.github.io/tsp-macro-dashboard/ (`index.html`), one-slide view `slide.html`.

`index.html` and `slide.html` are **generated** — edit `templates/`, `scripts/` or `config/`, not the pages.

## Refresh

```bash
python3 scripts/build.py              # snapshot = yesterday (Brasília time)
python3 scripts/build.py --date 2026-11-10 --dry-run
```

Needs the `bq` CLI with read access to `certified-data-repository`. A Maestro Schedule runs it daily at
01:00 America/Sao_Paulo. CDR reloads around 07:45 Brasília, so the 01:00 run publishes the previous day.

Exit code 2 means the safety check stopped the run: some KPI moved more than ±20% (with a floor of ±5, or
±$50k for revenue) since the last published snapshot. That usually means a bad upstream load. Investigate,
then re-run with `--force` if the change is real. The check is skipped on the first run of a new year,
because YTD values reset.

## Methodology

- **Scope:** suppliers in `CDR.TalentSupplier`, excluding the internal channels Toptal Direct Hire (5701288),
  HireGlobal (5404931) and Toptal Staffing (6327484, excluded from 2026-12-29).
- **Comparison:** each KPI is computed as of the snapshot date and as of the same date one year earlier.
  Flow KPIs (approvals, revenue, cycle times) cover Jan 1 → that date.
- **Point-in-time stock:** CDR keeps only current status, so past stock is rebuilt from
  Created/Activated/Updated timestamps (see `scripts/kpis.sql`).
- **Revenue** is `Finance.InvoicedRevenue.RevenueAmount` by `AllocatedToDate`. Invoices issued late for past
  dates make earlier YTD figures rise slightly over time.
- **Targets** are in `config/targets.json`, keyed by year. If a year has no targets, the latest earlier
  year's targets are shown and labelled with that year.

Calibration (2026-12-29): with the same exclusions as the hand-built 2026-11-10 page (Direct Hire +
HireGlobal), these definitions reproduce 10 of 12 KPIs exactly. The differences: Active Talents 206 vs 208
(status changes since then), revenue +$73k (late invoices), and the Total Suppliers 2025 baseline 413 vs 401
(the original was a one-off estimate).

`data/history.csv` keeps one row per published snapshot; `data/latest.json` holds the last published run.
