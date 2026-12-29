#!/usr/bin/env python3
"""Rebuild index.html and slide.html from BigQuery (CDR).

Usage:
  python3 scripts/build.py                 # snapshot = yesterday (Brasília), with safety checks
  python3 scripts/build.py --date 2026-11-10 --dry-run
  python3 scripts/build.py --force         # publish even if safety checks fail

Exit codes: 0 = pages written, 2 = safety check failed (nothing written), 1 = error.
Requires the `bq` CLI authenticated against certified-data-repository (override with $BQ_BIN).
"""
import argparse
import concurrent.futures
import csv
import datetime as dt
import html
import io
import json
import os
import pathlib
import subprocess
import sys
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXCLUDED_SUPPLIER_IDS = [5701288, 5404931, 6327484]  # Toptal Direct Hire, HireGlobal, Toptal Staffing (internal channels)

# Safety check: a daily refresh should move each KPI only slightly. Larger jumps usually
# mean a broken upstream load, so the run stops and leaves the published page unchanged.
MAX_REL_CHANGE = 0.20
MIN_ABS_CHANGE = {"default": 5, "gross_revenue": 50000, "onboarding_cycle_days": 10, "talent_lifecycle_days": 10}

# key, section, index title, slide title, kind, lower_is_better, index note
KPIS = [
    ("total_suppliers", "supplier", "Total Suppliers", "Total Suppliers", "count", False,
     "Sum of Applied, Active and Pending Talent status (excludes Rejected/Removed)."),
    ("active_suppliers", "supplier", "Active Suppliers", "Active Suppliers", "count", False,
     "Agreement+Tax signed AND ≥1 candidate reached Talent/MLS status."),
    ("active_suppliers_with_activity", "supplier", "Active Suppliers with Activity", "Active Suppliers w/ Activity", "count", False,
     "Of {active_suppliers} Active suppliers, {active_suppliers_with_activity} ({activity_pct}%) show any submission/application/engagement signal in the trailing 12 months."),
    ("suppliers_with_engagements", "supplier", "Suppliers with Engagements", "Suppliers with Engagements", "count", False,
     "Counts suppliers, not engagements."),
    ("onboarding_cycle_days", "supplier", "New-Supplier Onboarding Cycle Time", "New-Supplier Onboarding Time", "days", True,
     "Application → Active, excluding dormant cases."),
    ("active_talents", "talent", "Active Talents", "Active Talents", "count", False,
     "Total of Active talents."),
    ("new_talent_approvals", "talent", "New Talent Approvals/Activation", "New Talent Approvals/Activation", "count", False,
     "Active Talent — New Approvals, cumulative Jan 1 – {snapshot_long}. Target = gap between Active Talents target (889) and YTD 2025 level (140)."),
    ("talent_lifecycle_days", "talent", "Talent Submission Lifecycle", "Talent Submission Lifecycle", "days", True,
     "From Applied status to Approved."),
    ("sr_fulfillment", "fulfillment", "SR Fulfillment", "SR Fulfillment", "count", False,
     "Jobs with SR open fulfilled with a Talent from Supplier's Network."),
    ("non_sr_fulfillment", "fulfillment", "Non-SR Fulfillment", "Non-SR Fulfillment", "count", False,
     "Engagements without SR open = Total Active Engagements − SR Fulfillment."),
    ("total_active_engagements", "fulfillment", "Total Active Engagements", "Total Active Engagements", "count", False,
     "Total of active engagements with Supplier talents."),
    ("gross_revenue", "fulfillment", "Gross Revenue via Supplier Network", "Gross Revenue via Supplier Network", "usd", False,
     "Finance.InvoicedRevenue → Engagement → Talent → TalentSupplier. Cumulative Jan 1 – {snapshot_long}."),
]


def run_kpis(cut: dt.date) -> dict:
    sql = (ROOT / "scripts" / "kpis.sql").read_text()
    cmd = [os.environ.get("BQ_BIN", "bq"), "query", "--use_legacy_sql=false", "--format=csv", "--quiet",
           f"--parameter=cut:DATE:{cut.isoformat()}",
           f"--parameter=excluded_supplier_ids:ARRAY<INT64>:{json.dumps(EXCLUDED_SUPPLIER_IDS)}"]
    out = subprocess.run(cmd, input=sql, capture_output=True, text=True, timeout=600)
    if out.returncode != 0:
        raise RuntimeError(f"bq failed for {cut}: {out.stderr.strip() or out.stdout.strip()}")
    # A multi-statement script prints each statement's output; the KPI rows are the last CSV block.
    block = out.stdout.strip().split("\nk,v,n\n")[-1]
    rows = {}
    for r in csv.reader(io.StringIO(block)):
        if len(r) == 3 and r[0] not in ("k", ""):
            rows[r[0]] = {"v": float(r[1]) if r[1] else None, "n": int(float(r[2])) if r[2] else None}
    rows["non_sr_fulfillment"] = {"v": rows["total_active_engagements"]["v"] - rows["sr_fulfillment"]["v"], "n": None}
    missing = [k for k, *_ in KPIS if k not in rows or rows[k]["v"] is None]
    if missing:
        raise RuntimeError(f"KPIs missing for {cut}: {missing}")
    return rows


def fmt(v, kind, short=False):
    if kind == "days":
        return f"{v:.1f}d"
    if kind == "usd":
        return f"${v / 1e6:.2f}M" if short else f"${v:,.0f}"
    return f"{v:,.0f}"


def fmt_target(t, kind, short=False):
    return f"{t:g}d" if kind == "days" else fmt(t, kind, short)


def growth(cur, prior, lower_better):
    if not prior:
        return "na", "n/a"
    pct = (cur - prior) / prior * 100
    if abs(pct) < 0.05:
        return "flat", "→ 0.0%"
    good = (pct < 0) == lower_better
    return ("good" if good else "bad"), f"{'↑' if pct > 0 else '↓'} {abs(pct):.1f}%"


def progress(cur, target, lower_better):
    if lower_better:
        return 100 if cur <= target else round(target / cur * 100)
    return min(100, round(cur / target * 100))


def render_card(view, key, title, kind, lower, note, cur, prior, n, target, target_year, ctx, prior_label):
    cls, gtxt = growth(cur, prior, lower)
    pct = progress(cur, target, lower)
    short = view == "slide"
    tyear = "" if target_year == ctx["year"] else f" ({target_year})"
    if lower and cur <= target:
        cap = "Target exceeded" if short else f"Target exceeded — {fmt(cur, kind)} vs. {fmt_target(target, kind)} target (lower is better, n={n})"
    elif lower:
        cap = f"{pct}% to target (lower better)" if short else f"{pct}% progress to target (lower is better, n={n})"
    else:
        cap = "Target reached" if pct >= 100 else f"{pct}% of target"
    def e(x):
        return html.escape(x, quote=False)
    if view == "index":
        return f"""    <div class="card" style="--cat-color:var(--{ctx['section']})">
      <div class="kpi-name">{e(title)}</div>
      <div class="value-row"><span class="value">{fmt(cur, kind)}</span></div>
      <div class="compare-row"><span class="compare-label">vs {prior_label}</span><span class="growth {cls}">{gtxt}</span></div>
      <div class="compare-prior">was {fmt(prior, kind)}</div>
      <div class="target-row"><div class="target-track"><div class="target-fill" style="width:{pct}%"></div></div><span class="target-value">Target{tyear}: {fmt_target(target, kind)}</span></div>
      <div class="target-caption">{e(cap)}</div>
      <div class="note">{e(note.format(**ctx))}</div>
    </div>
"""
    return f"""    <div class="card" style="--cat-color:var(--{ctx['section']})">
      <div class="kpi-name">{e(title)}</div>
      <div class="value-row"><span class="value">{fmt(cur, kind, True)}</span><span class="growth {cls}">{gtxt}</span></div>
      <div class="compare-prior">was {fmt(prior, kind, True)} as of {prior_label}</div>
      <div class="target-row"><div class="target-track"><div class="target-fill" style="width:{pct}%"></div></div><span class="target-value">{fmt_target(target, kind, True)}{tyear}</span></div>
      <div class="target-caption">{e(cap)}</div>
    </div>
"""


def pick_targets(year):
    all_t = {k: v for k, v in json.loads((ROOT / "config" / "targets.json").read_text()).items() if k.isdigit()}
    usable = [int(y) for y in all_t if int(y) <= year] or [min(int(y) for y in all_t)]
    ty = max(usable)
    return all_t[str(ty)], ty


def safety_issues(cur, snapshot):
    path = ROOT / "data" / "latest.json"
    if not path.exists():
        return []
    prev = json.loads(path.read_text())
    if prev["snapshot"][:4] != snapshot.isoformat()[:4]:
        return []  # YTD reset on Jan 1; day-over-day comparison is meaningless
    issues = []
    for k, *_ in KPIS:
        a, b = prev["current"][k]["v"], cur[k]["v"]
        limit = max(MIN_ABS_CHANGE.get(k, MIN_ABS_CHANGE["default"]), abs(a) * MAX_REL_CHANGE)
        if abs(b - a) > limit:
            issues.append(f"{k}: {a:g} → {b:g} (limit ±{limit:g})")
    return issues


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", type=dt.date.fromisoformat,
                    help="snapshot date (default: yesterday in America/Sao_Paulo; CDR loads ~07:45 BRT)")
    ap.add_argument("--dry-run", action="store_true", help="print values, write nothing")
    ap.add_argument("--force", action="store_true", help="write even if safety checks fail")
    a = ap.parse_args()

    snap = a.date or dt.datetime.now(ZoneInfo("America/Sao_Paulo")).date() - dt.timedelta(days=1)
    try:
        prior_date = snap.replace(year=snap.year - 1)
    except ValueError:  # Feb 29
        prior_date = snap.replace(year=snap.year - 1, day=28)
    with concurrent.futures.ThreadPoolExecutor(2) as ex:
        cur_f, pri_f = ex.submit(run_kpis, snap), ex.submit(run_kpis, prior_date)
        cur, pri = cur_f.result(), pri_f.result()

    targets, target_year = pick_targets(snap.year)
    for k, *_ in KPIS:
        print(f"{k:32s} {cur[k]['v']:>14,.1f}  prior {pri[k]['v']:>14,.1f}  n={cur[k]['n']}")

    issues = safety_issues(cur, snap)
    if issues:
        print("SAFETY CHECK FAILED:\n  " + "\n  ".join(issues), file=sys.stderr)
        if not a.force:
            return 2
    if a.dry_run:
        return 0

    base_ctx = {
        "year": snap.year, "snapshot_long": snap.strftime("%b %-d, %Y"),
        "active_suppliers": f"{cur['active_suppliers']['v']:.0f}",
        "active_suppliers_with_activity": f"{cur['active_suppliers_with_activity']['v']:.0f}",
        "activity_pct": round(cur["active_suppliers_with_activity"]["v"] / cur["active_suppliers"]["v"] * 100)
        if cur["active_suppliers"]["v"] else 0,
    }
    prior_label = f"YTD {prior_date.year}"
    for view in ("index", "slide"):
        page = (ROOT / "templates" / f"{view}.html").read_text()
        page = page.replace("{{SNAPSHOT}}", snap.isoformat()).replace("{{YEAR}}", str(snap.year)) \
                   .replace("{{PRIOR_YEAR}}", str(prior_date.year))
        for section in ("supplier", "talent", "fulfillment"):
            cards = []
            for key, sec, ititle, stitle, kind, lower, note in KPIS:
                if sec != section:
                    continue
                cards.append(render_card(view, key, ititle if view == "index" else stitle, kind, lower, note,
                                         cur[key]["v"], pri[key]["v"], cur[key]["n"], targets[key], target_year,
                                         {**base_ctx, "section": section}, prior_label))
            page = page.replace("{{CARDS:" + section + "}}", "\n".join(cards).rstrip("\n"))
        assert "{{" not in page, f"unfilled placeholder in {view}"
        (ROOT / f"{view}.html").write_text(page)

    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / "latest.json").write_text(json.dumps(
        {"snapshot": snap.isoformat(), "prior_date": prior_date.isoformat(), "current": cur, "prior": pri,
         "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}, indent=2) + "\n")
    hist = ROOT / "data" / "history.csv"
    rows = list(csv.reader(hist.open())) if hist.exists() else []
    header = ["snapshot"] + [k for k, *_ in KPIS]
    rows = [r for r in rows[1:] if r and r[0] != snap.isoformat()]  # re-runs replace the day's row
    rows.append([snap.isoformat()] + [f"{cur[k]['v']:.2f}".rstrip("0").rstrip(".") for k, *_ in KPIS])
    with hist.open("w", newline="") as f:
        csv.writer(f).writerows([header] + sorted(rows))
    print(f"Wrote index.html and slide.html for snapshot {snap}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - surface any failure as exit 1 for the scheduler
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
