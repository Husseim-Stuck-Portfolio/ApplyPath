"""Offline HTML dashboard export (inspired by ai-job-search ``/html-report``).

Builds one self-contained HTML file from the local job inventory: KPIs, a
stage funnel, status mix, monthly applications, channels, top companies, the
follow-up queue and a filterable table. No scripts or fonts are loaded from
the internet, and no contact details, answers or documents are included.
"""

from __future__ import annotations

import html
import json
from collections import Counter
from datetime import date, datetime

FUNNEL_STAGES = (
    ("Discovered", 0), ("Reviewed", 1), ("Shortlisted", 2), ("Prepared", 3),
    ("Applied", 4), ("Screening", 5), ("Interview", 6), ("Offer", 7),
)
STAGE_RANK = {
    "discovered": 0, "reviewing": 1, "shortlisted": 2, "preparing": 3, "ready_for_review": 3,
    "rxresume_saved": 3, "submitted_verified": 4, "submission_unknown": 4, "screening": 5,
    "interview": 6, "offer": 7,
}
OUTCOME_STATUSES = {"rejected", "not_interested", "closed"}


def stage_rank(job: dict) -> int:
    status = str(job.get("status") or "discovered")
    if status in OUTCOME_STATUSES:
        return 4 if job.get("latest_applied_on") else 1
    return STAGE_RANK.get(status, 0)


def funnel_counts(jobs: list[dict]) -> list[tuple[str, int]]:
    ranks = [stage_rank(job) for job in jobs]
    return [(label, sum(rank >= threshold for rank in ranks)) for label, threshold in FUNNEL_STAGES]


def report_metrics(jobs: list[dict]) -> dict:
    applied = [job for job in jobs if stage_rank(job) >= 4]
    responded = [job for job in applied if stage_rank(job) >= 5 or job.get("status") == "rejected"]
    progressed = [job for job in applied if stage_rank(job) >= 5]
    active = [job for job in jobs if job.get("status") not in OUTCOME_STATUSES]
    return {
        "total": len(jobs),
        "active": len(active),
        "applied": len(applied),
        "response_rate": round(100 * len(responded) / len(applied)) if applied else 0,
        "progress_rate": round(100 * len(progressed) / len(applied)) if applied else 0,
        "interviews": sum(stage_rank(job) >= 6 for job in jobs),
        "offers": sum(job.get("status") == "offer" for job in jobs),
    }


def monthly_applications(jobs: list[dict], months: int = 12) -> list[tuple[str, int]]:
    today = date.today()
    keys = []
    year, month = today.year, today.month
    for _ in range(months):
        keys.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    keys.reverse()
    counts = Counter(str(job.get("latest_applied_on") or "")[:7] for job in jobs if job.get("latest_applied_on"))
    return [(key, counts.get(key, 0)) for key in keys]


def _bars_svg(rows: list[tuple[str, int]], *, width: int = 560, bar_height: int = 22, color: str = "var(--accent)") -> str:
    if not rows:
        return '<p class="muted">No data yet.</p>'
    peak = max((value for _, value in rows), default=0) or 1
    label_width = 150
    height = len(rows) * (bar_height + 8) + 4
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">']
    for index, (label, value) in enumerate(rows):
        y = index * (bar_height + 8) + 2
        length = max(2, (width - label_width - 60) * value / peak) if value else 0
        parts.append(f'<text x="{label_width - 8}" y="{y + bar_height * 0.7}" text-anchor="end" class="lbl">{html.escape(label[:22])}</text>')
        parts.append(f'<rect x="{label_width}" y="{y}" width="{length:.1f}" height="{bar_height}" rx="5" fill="{color}"><title>{html.escape(label)}: {value}</title></rect>')
        parts.append(f'<text x="{label_width + length + 6:.1f}" y="{y + bar_height * 0.7}" class="val">{value}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _columns_svg(rows: list[tuple[str, int]], *, width: int = 560, height: int = 180) -> str:
    if not rows:
        return '<p class="muted">No data yet.</p>'
    peak = max((value for _, value in rows), default=0) or 1
    slot = width / len(rows)
    bar = slot * 0.62
    parts = [f'<svg viewBox="0 0 {width} {height + 34}" role="img" class="chart">']
    for index, (label, value) in enumerate(rows):
        bar_height = (height - 20) * value / peak
        x = index * slot + (slot - bar) / 2
        y = height - bar_height
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar:.1f}" height="{bar_height:.1f}" rx="4" fill="var(--accent)"><title>{html.escape(label)}: {value}</title></rect>')
        if value:
            parts.append(f'<text x="{x + bar / 2:.1f}" y="{y - 4:.1f}" text-anchor="middle" class="val">{value}</text>')
        parts.append(f'<text x="{x + bar / 2:.1f}" y="{height + 16}" text-anchor="middle" class="lbl">{html.escape(label[2:] if len(label) == 7 else label)}</text>')
    parts.append(f'<line x1="0" x2="{width}" y1="{height}" y2="{height}" class="axis"/></svg>')
    return "".join(parts)


def _funnel_html(rows: list[tuple[str, int]]) -> str:
    peak = max((value for _, value in rows), default=0) or 1
    items = []
    previous = None
    for label, value in rows:
        rate = f"{round(100 * value / previous)}% of previous" if previous else "Starting point"
        items.append(
            f'<div class="funnel-row"><span class="funnel-label">{html.escape(label)}</span>'
            f'<span class="funnel-track"><span class="funnel-fill" style="width:{max(2, 100 * value / peak):.1f}%"></span></span>'
            f'<span class="funnel-value">{value}</span><span class="muted small">{rate}</span></div>'
        )
        previous = value or None
    return "".join(items)


def build_html_report(jobs: list[dict], *, channels: dict[int, str] | None = None, followups: list[dict] | None = None, status_labels: dict[str, str] | None = None, title: str = "ApplyPath report") -> str:
    channels = channels or {}
    followups = followups or []
    status_labels = status_labels or {}
    metrics = report_metrics(jobs)
    funnel = funnel_counts(jobs)
    statuses = Counter(status_labels.get(str(job.get("status")), str(job.get("status") or "")) for job in jobs)
    channel_counts = Counter(channels.get(int(job.get("id") or 0), "Manual / imported") for job in jobs)
    company_counts = Counter(str(job.get("company") or "Unknown") for job in jobs)
    table_rows = [
        {
            "id": int(job.get("id") or 0),
            "title": str(job.get("title") or ""),
            "company": str(job.get("company") or ""),
            "location": str(job.get("location") or ""),
            "status": status_labels.get(str(job.get("status")), str(job.get("status") or "")),
            "applied": str(job.get("latest_applied_on") or ""),
            "seen": str(job.get("first_seen_at") or "")[:10],
            "channel": channels.get(int(job.get("id") or 0), "Manual / imported"),
            "url": str(job.get("url") or ""),
        }
        for job in jobs
    ]
    payload = json.dumps(table_rows, ensure_ascii=False).replace("</", "<\\/")
    followup_rows = "".join(
        f"<tr><td>{html.escape(row['title'])}</td><td>{html.escape(row['company'])}</td><td>{html.escape(row['applied_on'] or '—')}</td>"
        f"<td>{'' if row['silent_days'] is None else row['silent_days']}</td><td>{row['follow_ups_sent']}</td><td><span class=\"pill {row['tone']}\">{html.escape(row['state'])}</span></td></tr>"
        for row in followups
    ) or '<tr><td colspan="6" class="muted">No applications need a follow-up.</td></tr>'
    kpis = [
        ("Roles tracked", metrics["total"], f"{metrics['active']} active"),
        ("Applied", metrics["applied"], "includes unconfirmed"),
        ("Response rate", f"{metrics['response_rate']}%", "replies incl. rejections"),
        ("Progress rate", f"{metrics['progress_rate']}%", "screening or later"),
        ("Interviews", metrics["interviews"], "reached interview"),
        ("Offers", metrics["offers"], ""),
    ]
    kpi_html = "".join(
        f'<div class="kpi"><div class="kpi-label">{html.escape(label)}</div><div class="kpi-value">{html.escape(str(value))}</div><div class="muted small">{html.escape(note)}</div></div>'
        for label, value, note in kpis
    )
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    status_options = "".join(f'<option>{html.escape(name)}</option>' for name in sorted(statuses))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root{{--bg:#f6f8fb;--card:#fff;--ink:#132944;--muted:#64758b;--line:#e3eaf2;--accent:#16877f;--accent2:#2f6fb0}}
:root[data-theme=dark]{{--bg:#0f1720;--card:#16212d;--ink:#e6eef6;--muted:#93a4b8;--line:#253445;--accent:#2bc0b2;--accent2:#6aa8e8}}
@media (prefers-color-scheme:dark){{:root:not([data-theme=light]){{--bg:#0f1720;--card:#16212d;--ink:#e6eef6;--muted:#93a4b8;--line:#253445;--accent:#2bc0b2;--accent2:#6aa8e8}}}}
*{{box-sizing:border-box}}body{{margin:0;font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif;background:var(--bg);color:var(--ink)}}
header{{padding:28px 36px;background:linear-gradient(125deg,#102a43,#1c4964 60%,#207879);color:#fff;display:flex;justify-content:space-between;align-items:center;gap:16px}}
header h1{{margin:0;font-size:1.6rem;letter-spacing:-.02em}}header p{{margin:.2rem 0 0;color:#cfe3ea}}
button{{border:1px solid rgba(255,255,255,.4);background:transparent;color:inherit;border-radius:10px;padding:.45rem .8rem;cursor:pointer;font:inherit}}
main{{max-width:1280px;margin:0 auto;padding:24px 28px 60px}}
.grid{{display:grid;gap:16px}}.kpis{{grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}}.two{{grid-template-columns:repeat(auto-fit,minmax(420px,1fr))}}
.card,.kpi{{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px 20px}}
.kpi-label{{color:var(--muted);font-size:.78rem;font-weight:700;letter-spacing:.06em;text-transform:uppercase}}.kpi-value{{font-size:2rem;font-weight:780;margin:.2rem 0}}
h2{{font-size:1.05rem;margin:0 0 12px}}.muted{{color:var(--muted)}}.small{{font-size:.8rem}}
.chart{{width:100%;height:auto}}.chart .lbl{{fill:var(--muted);font-size:12px}}.chart .val{{fill:var(--ink);font-size:12px;font-weight:700}}.chart .axis{{stroke:var(--line)}}
.funnel-row{{display:grid;grid-template-columns:110px 1fr 46px 130px;gap:10px;align-items:center;margin:7px 0}}.funnel-track{{background:var(--line);border-radius:99px;height:14px;overflow:hidden}}
.funnel-fill{{display:block;height:100%;background:linear-gradient(90deg,var(--accent),var(--accent2));border-radius:99px}}.funnel-value{{font-weight:750;text-align:right}}
table{{width:100%;border-collapse:collapse;font-size:.9rem}}th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}}th{{color:var(--muted);font-size:.75rem;text-transform:uppercase;letter-spacing:.05em;cursor:pointer}}
.filters{{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px}}input,select{{background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:10px;padding:.45rem .7rem;font:inherit}}
.pill{{border-radius:99px;padding:.12rem .55rem;font-size:.75rem;font-weight:700;background:var(--line)}}.pill.yellow{{background:#ffefb8;color:#68520a}}.pill.teal{{background:#c9efe9;color:#0f5a53}}.pill.blue{{background:#cce8f8;color:#164d71}}
a{{color:var(--accent2)}}section{{margin-top:18px}}footer{{color:var(--muted);font-size:.8rem;margin-top:30px}}
</style></head><body>
<header><div><h1>{html.escape(title)}</h1><p>Generated {generated} · {metrics['total']} roles · local data only</p></div><button id="theme" type="button">Toggle theme</button></header>
<main>
<div class="grid kpis">{kpi_html}</div>
<section class="grid two">
<div class="card"><h2>Stage funnel</h2>{_funnel_html(funnel)}<p class="muted small">Each role counts toward every stage it has reached. Outcomes count as applied when an application date exists.</p></div>
<div class="card"><h2>Applications per month</h2>{_columns_svg(monthly_applications(jobs))}</div>
</section>
<section class="grid two">
<div class="card"><h2>Status mix</h2>{_bars_svg(statuses.most_common(12))}</div>
<div class="card"><h2>Channels</h2>{_bars_svg(channel_counts.most_common(10), color="var(--accent2)")}</div>
</section>
<section class="grid two">
<div class="card"><h2>Top companies</h2>{_bars_svg(company_counts.most_common(10))}</div>
<div class="card"><h2>Follow-up queue</h2><table><thead><tr><th>Role</th><th>Company</th><th>Applied</th><th>Silent days</th><th>Sent</th><th>State</th></tr></thead><tbody>{followup_rows}</tbody></table></div>
</section>
<section class="card"><h2>All roles</h2>
<div class="filters"><input id="q" placeholder="Search role, company, location" size="34"><select id="status"><option value="">All statuses</option>{status_options}</select><span id="count" class="muted small"></span></div>
<table id="jobs"><thead><tr><th data-k="title">Role</th><th data-k="company">Company</th><th data-k="location">Location</th><th data-k="status">Status</th><th data-k="applied">Applied</th><th data-k="seen">First seen</th><th data-k="channel">Channel</th></tr></thead><tbody></tbody></table>
</section>
<footer>Created by ApplyPath from the local SQLite inventory. Contact details, answers and documents are not included.</footer>
</main>
<script>
const rows={payload};let sortKey="seen",dir=-1;
const esc=s=>String(s).replace(/[&<>"]/g,c=>({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}})[c]);
function render(){{const q=document.getElementById('q').value.toLowerCase();const st=document.getElementById('status').value;
const out=rows.filter(r=>(!st||r.status===st)&&(!q||(r.title+' '+r.company+' '+r.location).toLowerCase().includes(q)))
.sort((a,b)=>String(a[sortKey]).localeCompare(String(b[sortKey]))*dir);
document.querySelector('#jobs tbody').innerHTML=out.map(r=>`<tr><td>${{r.url&&/^https?:/.test(r.url)?`<a href="${{esc(r.url)}}" rel="noopener noreferrer" target="_blank">${{esc(r.title)}}</a>`:esc(r.title)}}</td><td>${{esc(r.company)}}</td><td>${{esc(r.location)}}</td><td>${{esc(r.status)}}</td><td>${{esc(r.applied)}}</td><td>${{esc(r.seen)}}</td><td>${{esc(r.channel)}}</td></tr>`).join('');
document.getElementById('count').textContent=out.length+' of '+rows.length+' roles';}}
document.getElementById('q').addEventListener('input',render);document.getElementById('status').addEventListener('change',render);
document.querySelectorAll('#jobs th').forEach(th=>th.addEventListener('click',()=>{{const k=th.dataset.k;dir=(sortKey===k)?-dir:1;sortKey=k;render();}}));
document.getElementById('theme').addEventListener('click',()=>{{const r=document.documentElement;const dark=r.dataset.theme==='dark'||(!r.dataset.theme&&matchMedia('(prefers-color-scheme: dark)').matches);r.dataset.theme=dark?'light':'dark';}});
render();
</script></body></html>
"""


def job_channels(connection) -> dict[int, str]:
    """First recorded source for each job, for the channel chart."""
    rows = connection.execute(
        "SELECT job_id, source FROM job_sources ORDER BY first_seen_at ASC, id ASC"
    ).fetchall()
    result: dict[int, str] = {}
    for row in rows:
        result.setdefault(int(row["job_id"]), str(row["source"] or "Manual").replace("_", " ").title())
    return result
