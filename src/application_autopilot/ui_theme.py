"""Shared visual system for the Streamlit dashboard.

All helpers return or render small, escaped HTML fragments so pages can build
richer layouts (stat cards, focus tiles, score pills, funnels, heatmaps)
without new dependencies.
"""

from __future__ import annotations

import html as html_lib

import streamlit as st

TONES = {
    "green": ("#e4f7e9", "#185b2d", "#9dd6ad"),
    "teal": ("#dcf3ef", "#0f5a53", "#8fd3c8"),
    "blue": ("#e5f3fc", "#164d71", "#9dcce9"),
    "yellow": ("#fff6d6", "#68520a", "#e9d27f"),
    "red": ("#fde8e7", "#7c2420", "#e9aaa6"),
    "grey": ("#eef2f6", "#4a5a6c", "#d3dce6"),
    "violet": ("#efeafd", "#4b2f8f", "#c9bbf3"),
}

CSS = """
<style>
  :root {
    --ap-ink: #102a43; --ap-ink-2: #334e68; --ap-muted: #627d98; --ap-line: #e1e8f0;
    --ap-surface: #ffffff; --ap-surface-2: #f5f8fb; --ap-accent: #16877f; --ap-accent-2: #2f6fb0;
    --ap-radius: 16px; --ap-shadow: 0 6px 20px rgba(16,42,67,.06);
  }
  /* 4.4rem keeps the usage bar clear of Streamlit's top toolbar (Deploy / menu). */
  .main .block-container, [data-testid="stMainBlockContainer"] { max-width: 1560px; padding-top: 4.4rem; padding-bottom: 3.5rem; }
  h1, h2, h3, h4 { letter-spacing: -0.025em; color: var(--ap-ink); }
  h3 { margin-top: 1.4rem; }

  /* Sidebar */
  [data-testid="stSidebar"] { background: linear-gradient(180deg,#0f2438 0%,#14324a 55%,#123e47 100%); border-right: none; }
  [data-testid="stSidebar"] * { color: #dbe7f0; }
  [data-testid="stSidebar"] [data-testid="stCaptionContainer"], [data-testid="stSidebar"] small { color: #9fb6c8 !important; }
  [data-testid="stSidebar"] input { background: rgba(255,255,255,.08) !important; color: #fff !important; border-color: rgba(255,255,255,.18) !important; }
  [data-testid="stSidebar"] .stButton button { width: 100%; justify-content: flex-start; text-align: left; background: transparent; border: 1px solid transparent; color: #d4e3ee; min-height: 2.15rem; padding: .25rem .7rem; border-radius: 10px; font-weight: 560; box-shadow: none; }
  [data-testid="stSidebar"] .stButton button p { font-size: .92rem; }
  [data-testid="stSidebar"] .stButton button div { justify-content: flex-start; }
  [data-testid="stSidebar"] .stButton button:hover { background: rgba(255,255,255,.08); border-color: rgba(255,255,255,.08); color: #fff; }
  [data-testid="stSidebar"] [data-testid="stBaseButton-primary"] { background: linear-gradient(120deg,rgba(43,192,178,.32),rgba(47,111,176,.28)) !important; border-color: rgba(120,220,210,.35) !important; color: #fff !important; box-shadow: none !important; }
  [data-testid="stSidebar"] [data-testid="stVerticalBlock"] { gap: .18rem; }
  /* Streamlit gives markdown blocks margin-bottom:-1rem to offset its default 1rem gap.
     With the tighter sidebar gap above, that pulls custom HTML (brand, section labels,
     Search pulse card) under the next element, so reset it here. */
  [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] { margin-bottom: 0; }
  .ap-brand { display: flex; align-items: center; gap: .6rem; margin: .2rem 0 .1rem; }
  .ap-brand-mark { width: 2.2rem; height: 2.2rem; border-radius: 12px; display: grid; place-items: center; background: linear-gradient(135deg,#2bc0b2,#2f6fb0); font-size: 1.15rem; box-shadow: 0 6px 16px rgba(43,192,178,.35); }
  .ap-brand-name { font-weight: 800; letter-spacing: .08em; font-size: .95rem; color: #fff; }
  .ap-brand-sub { font-size: .72rem; color: #9fb6c8; }
  .ap-nav-section { font-size: .68rem; font-weight: 800; letter-spacing: .14em; text-transform: uppercase; color: #7f9bb1 !important; margin: .9rem 0 .15rem .35rem; }
  .ap-side-progress { background: rgba(255,255,255,.07); border: 1px solid rgba(255,255,255,.08); border-radius: 12px; padding: .65rem .75rem; margin-top: .4rem; }
  .ap-side-progress-bar { height: 6px; border-radius: 99px; background: rgba(255,255,255,.12); overflow: hidden; margin: .35rem 0 .25rem; }
  .ap-side-progress-bar span { display: block; height: 100%; background: linear-gradient(90deg,#2bc0b2,#6aa8e8); }
  .ap-quick-hit { font-size: .8rem; padding: .35rem .5rem; border-radius: 9px; background: rgba(255,255,255,.06); margin-bottom: .25rem; line-height: 1.3; }
  .ap-quick-hit a { color: #8fe3d9 !important; text-decoration: none; }

  /* Hero */
  .autopilot-hero, .ap-hero { position: relative; overflow: hidden; border-radius: 22px; padding: 26px 30px; margin: 0 0 1.25rem; color: #fff;
    background: radial-gradient(circle at 88% 12%,rgba(43,192,178,.35),transparent 30%), radial-gradient(circle at 70% 120%,rgba(106,168,232,.28),transparent 35%), linear-gradient(125deg,#0f2438,#1c4964 60%,#1d7474);
    box-shadow: 0 16px 34px rgba(16,42,67,.14); }
  .autopilot-hero h1, .ap-hero h1 { color: #fff !important; margin: .15rem 0 .35rem; font-size: 1.95rem; }
  .autopilot-hero p, .ap-hero p { color: #d3e6ee; margin: 0; font-size: 1.0rem; max-width: 980px; }
  .autopilot-kicker { color: #9fd9d1; font-size: .78rem; font-weight: 800; letter-spacing: .14em; text-transform: uppercase; }
  .ap-hero-stats { display: flex; gap: .6rem; flex-wrap: wrap; margin-top: .9rem; }
  .ap-hero-stat { background: rgba(255,255,255,.1); border: 1px solid rgba(255,255,255,.15); border-radius: 12px; padding: .38rem .75rem; font-size: .84rem; color: #eaf4f8; }
  .ap-hero-stat b { color: #fff; font-size: 1rem; margin-right: .25rem; }

  /* Stat cards */
  .ap-stat { border: 1px solid var(--ap-line); border-radius: var(--ap-radius); padding: 14px 16px; background: linear-gradient(150deg,#fff,#f4f8fb); box-shadow: var(--ap-shadow); min-height: 108px; }
  .ap-stat-top { display: flex; align-items: center; justify-content: space-between; }
  .ap-stat-label { color: var(--ap-muted); font-size: .74rem; font-weight: 750; letter-spacing: .07em; text-transform: uppercase; }
  .ap-stat-icon { width: 2rem; height: 2rem; border-radius: 10px; display: grid; place-items: center; font-size: 1rem; }
  .ap-stat-value { color: var(--ap-ink); font-size: 1.9rem; font-weight: 800; line-height: 1.15; margin: .35rem 0 .1rem; }
  .ap-stat-note { color: var(--ap-muted); font-size: .8rem; }

  /* Focus tiles */
  .ap-focus { border-radius: var(--ap-radius); padding: 14px 16px 10px; border: 1px solid var(--ap-line); background: #fff; min-height: 112px; box-shadow: var(--ap-shadow); }
  .ap-focus-head { display: flex; align-items: center; gap: .55rem; }
  .ap-focus-count { font-size: 1.65rem; font-weight: 820; color: var(--ap-ink); }
  .ap-focus-title { font-weight: 750; color: var(--ap-ink); }
  .ap-focus-body { color: var(--ap-muted); font-size: .86rem; margin-top: .25rem; line-height: 1.35; }

  /* Chips, pills, badges */
  .autopilot-chip, .ap-chip { background: #edf4f6; color: #23596a; border-radius: 999px; padding: .2rem .6rem; font-size: .75rem; font-weight: 650; display: inline-block; margin: .12rem .2rem .12rem 0; border: 1px solid transparent; }
  .ap-pill { display: inline-flex; align-items: center; gap: .3rem; border-radius: 999px; padding: .18rem .62rem; font-size: .76rem; font-weight: 750; border: 1px solid; margin: .1rem .25rem .1rem 0; white-space: nowrap; }
  .ap-score { display: inline-flex; align-items: center; justify-content: center; min-width: 3.2rem; height: 3.2rem; border-radius: 50%; font-weight: 820; font-size: 1.05rem; border: 3px solid; }

  /* Funnel */
  .ap-funnel-row { display: grid; grid-template-columns: 104px 1fr 42px 92px; gap: 10px; align-items: center; margin: 6px 0; font-size: .88rem; }
  .ap-funnel-track { background: #e9eff5; border-radius: 99px; height: 13px; overflow: hidden; }
  .ap-funnel-fill { display: block; height: 100%; border-radius: 99px; background: linear-gradient(90deg,#16877f,#2f6fb0); }
  .ap-funnel-value { font-weight: 800; text-align: right; color: var(--ap-ink); }
  .ap-funnel-rate { color: var(--ap-muted); font-size: .76rem; }

  /* Dimension bars */
  .ap-dim { display: grid; grid-template-columns: 190px 1fr 56px; gap: 10px; align-items: center; margin: 5px 0; font-size: .86rem; }
  .ap-dim-track { background: #e9eff5; border-radius: 99px; height: 10px; overflow: hidden; }
  .ap-dim-fill { display: block; height: 100%; border-radius: 99px; background: linear-gradient(90deg,#2bc0b2,#16877f); }
  .ap-dim-note { grid-column: 1 / -1; color: var(--ap-muted); font-size: .76rem; margin: -2px 0 4px; }

  /* Heatmap */
  .ap-heat-row { display: grid; grid-template-columns: 150px 1fr; gap: 10px; align-items: start; margin: 8px 0; }
  .ap-heat-group { font-weight: 750; color: var(--ap-ink-2); font-size: .85rem; padding-top: .35rem; }
  .ap-heat-cells { display: flex; flex-wrap: wrap; gap: 6px; }
  .ap-heat-cell { border-radius: 10px; padding: .35rem .6rem; font-size: .78rem; font-weight: 650; border: 2px solid transparent; min-width: 92px; }
  .ap-heat-cell small { display: block; font-weight: 500; opacity: .85; }
  .ap-legend { display: flex; gap: .8rem; flex-wrap: wrap; color: var(--ap-muted); font-size: .78rem; margin: .3rem 0 .6rem; }
  .ap-legend span { display: inline-flex; align-items: center; gap: .3rem; }
  .ap-legend i { width: .9rem; height: .9rem; border-radius: 4px; display: inline-block; }

  /* Existing component polish */
  [data-testid="stMetric"] { background: linear-gradient(145deg,#fff,#f2f7fb); border: 1px solid var(--ap-line); border-radius: var(--ap-radius); padding: 14px 18px; box-shadow: var(--ap-shadow); min-height: 104px; }
  [data-testid="stMetricLabel"] { color: var(--ap-muted); font-weight: 650; }
  [data-testid="stMetricValue"] { color: var(--ap-ink); }
  div[data-testid="stVerticalBlockBorderWrapper"] { border-radius: var(--ap-radius); border-color: var(--ap-line); background: linear-gradient(160deg,rgba(255,255,255,.95),rgba(247,250,253,.92)); }
  div[data-testid="stHorizontalBlock"] { gap: 1rem; }
  .autopilot-card-title { font-weight: 760; color: var(--ap-ink); font-size: 1.06rem; line-height: 1.3; }
  .autopilot-card-meta { color: var(--ap-muted); font-size: .9rem; margin-top: .15rem; }
  .autopilot-card-tone-marker { display: none !important; }
  .autopilot-card-tone-label { display: inline-flex; gap: .35rem; align-items: center; border-radius: 999px; padding: .28rem .65rem; margin: .3rem 0 .2rem; font-size: .78rem; font-weight: 700; }
  div[data-testid="stVerticalBlockBorderWrapper"]:has(.autopilot-card-tone-yellow) { background: #fff6d6 !important; border-color: #e9d27f !important; }
  div[data-testid="stVerticalBlockBorderWrapper"]:has(.autopilot-card-tone-red) { background: #fde8e7 !important; border-color: #e9aaa6 !important; }
  div[data-testid="stVerticalBlockBorderWrapper"]:has(.autopilot-card-tone-green) { background: #e4f7e9 !important; border-color: #9dd6ad !important; }
  div[data-testid="stVerticalBlockBorderWrapper"]:has(.autopilot-card-tone-blue) { background: #e5f3fc !important; border-color: #9dcce9 !important; }
  .autopilot-card-tone-label.autopilot-card-tone-yellow { background: #ffefb8; color: #68520a; }
  .autopilot-card-tone-label.autopilot-card-tone-red { background: #fbd2cf; color: #7c2420; }
  .autopilot-card-tone-label.autopilot-card-tone-green { background: #c9efd3; color: #185b2d; }
  .autopilot-card-tone-label.autopilot-card-tone-blue { background: #cce8f8; color: #164d71; }
  div[data-testid="stVerticalBlockBorderWrapper"]:has(.autopilot-card-tone-orange) { background: #fff1e0 !important; border-color: #f2b872 !important; box-shadow: 0 0 0 1px #f8d3a6 inset; }
  .autopilot-card-tone-label.autopilot-card-tone-orange { background: #ffdcb3; color: #7a3d00; }
  .autopilot-workflow-map { display: grid; grid-template-columns: minmax(0,1fr) 28px minmax(0,1fr) 28px minmax(0,1fr) 28px minmax(0,1fr) 28px minmax(0,1fr) 28px minmax(0,1fr) 28px minmax(0,1fr); align-items: stretch; gap: .45rem; margin: .7rem 0 1.5rem; }
  .autopilot-workflow-node { border: 1px solid #dce7ef; border-radius: 16px; padding: .9rem .8rem; background: linear-gradient(150deg,#fff,#f3f8fb); min-height: 125px; }
  .autopilot-workflow-node strong { display: block; color: #173a53; margin: .3rem 0 .25rem; }
  .autopilot-workflow-node small { display: block; color: #62758a; line-height: 1.35; }
  .autopilot-workflow-number { display: inline-flex; width: 1.75rem; height: 1.75rem; align-items: center; justify-content: center; border-radius: 50%; color: #fff; background: #176b73; font-weight: 750; font-size: .8rem; }
  .autopilot-workflow-arrow { align-self: center; text-align: center; color: #7190a3; font-size: 1.35rem; font-weight: 800; }
  @media (max-width: 1100px) { .autopilot-workflow-map { grid-template-columns: 1fr; } .autopilot-workflow-node { min-height: auto; } .autopilot-workflow-arrow { transform: rotate(90deg); line-height: .9; } }
  .autopilot-stage { min-height: 108px; border: 1px solid var(--ap-line); border-radius: 17px; padding: 15px 16px; background: linear-gradient(155deg,#fff,#f4f8fb); box-shadow: 0 4px 14px rgba(24,48,78,.035); }
  .autopilot-stage-label { color: #61738a; font-size: .8rem; font-weight: 700; letter-spacing: .045em; text-transform: uppercase; }
  .autopilot-stage-value { color: var(--ap-ink); font-size: 1.8rem; font-weight: 780; line-height: 1.2; margin: .38rem 0 .2rem; }
  .autopilot-stage-note { color: #6b7d91; font-size: .8rem; }
  .autopilot-section-note, .ap-note { color: #65778e; margin-top: -.45rem; margin-bottom: 1rem; }
  .autopilot-setting-row { padding: .68rem .8rem; border: 1px solid #e5ecf3; border-radius: 13px; background: rgba(255,255,255,.75); }
  [data-testid="stCheckbox"] label { cursor: pointer; }
  .stButton button, .stLinkButton a, .stDownloadButton button { border-radius: 11px; font-weight: 650; min-height: 2.5rem; }
  input[type="radio"], input[type="checkbox"] { accent-color: #16877f; }
  [data-testid="stBaseButton-primary"] { background: linear-gradient(120deg,#176b73,#16877f) !important; border-color: #176b73 !important; color: #fff !important; box-shadow: 0 5px 13px rgba(23,107,115,.18); }
  [data-testid="stBaseButton-primary"]:hover { background: linear-gradient(120deg,#125c63,#11776f) !important; border-color: #125c63 !important; }
  [data-testid="stDataFrame"] { border: 1px solid var(--ap-line); border-radius: 14px; overflow: hidden; }
  [data-testid="stExpander"] { border-radius: 14px; border-color: var(--ap-line); }
  [data-testid="stTabs"] button[role="tab"] { font-weight: 650; }
  /* Claude usage header */
  .ap-usage { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem .9rem; border: 1px solid var(--ap-line); background: linear-gradient(120deg,#ffffff,#f1f7f9); border-radius: 14px; padding: .5rem .85rem; margin: -.3rem 0 .9rem; box-shadow: 0 3px 12px rgba(16,42,67,.04); font-size: .84rem; color: var(--ap-ink-2); }
  .ap-usage-seg { display: inline-flex; align-items: center; gap: .4rem; white-space: nowrap; }
  .ap-usage-seg b { color: var(--ap-ink); }
  .ap-usage-label { color: var(--ap-muted); font-size: .7rem; font-weight: 800; letter-spacing: .08em; text-transform: uppercase; }
  .ap-usage-bar { width: 84px; height: 7px; border-radius: 99px; background: #e3ebf2; overflow: hidden; display: inline-block; }
  .ap-usage-bar span { display: block; height: 100%; border-radius: 99px; }
  .ap-usage-sep { width: 1px; height: 1.1rem; background: var(--ap-line); }
  .ap-usage-note { color: var(--ap-muted); font-size: .74rem; }
  .ap-queue-row { display: grid; grid-template-columns: 2.2rem 1fr auto; gap: .6rem; align-items: center; }
  .ap-order { width: 2rem; height: 2rem; border-radius: 10px; display: grid; place-items: center; font-weight: 800; background: #e5f3fc; color: #164d71; }
  /* Run-command buttons: keep labels on one line instead of growing tall in narrow cards */
  [class*="st-key-cmdbar_"] .stButton button { min-height: 2.35rem; padding: .3rem .7rem; }
  [class*="st-key-cmdbar_"] .stButton button p { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-size: .9rem; }
  [class*="st-key-cmdbar_"] [data-testid="stVerticalBlock"] { gap: .4rem; }
</style>
"""


def apply_theme() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def esc(value: object) -> str:
    return html_lib.escape(str(value if value is not None else ""))


def hero(kicker: str, title: str, description: str, stats: list[tuple[str, str]] | None = None) -> None:
    stats_html = ""
    if stats:
        stats_html = '<div class="ap-hero-stats">' + "".join(
            f'<span class="ap-hero-stat"><b>{esc(value)}</b>{esc(label)}</span>' for value, label in stats
        ) + "</div>"
    st.markdown(
        f'<div class="ap-hero"><div class="autopilot-kicker">{esc(kicker)}</div><h1>{esc(title)}</h1>'
        f'<p>{esc(description)}</p>{stats_html}</div>',
        unsafe_allow_html=True,
    )


def deadline_pill(days: int) -> str:
    if days == 0:
        label = "Deadline TODAY"
    elif days == 1:
        label = "Deadline tomorrow"
    else:
        label = f"Deadline in {days}d"
    return pill(label, "yellow", "⏰")


def pill(label: str, tone: str = "grey", icon: str = "") -> str:
    background, colour, border = TONES.get(tone, TONES["grey"])
    return f'<span class="ap-pill" style="background:{background};color:{colour};border-color:{border}">{esc(icon + " " if icon else "")}{esc(label)}</span>'


def stat_card(label: str, value: object, note: str = "", icon: str = "", tone: str = "teal") -> str:
    background, colour, _ = TONES.get(tone, TONES["teal"])
    icon_html = f'<span class="ap-stat-icon" style="background:{background};color:{colour}">{esc(icon)}</span>' if icon else ""
    return (
        f'<div class="ap-stat"><div class="ap-stat-top"><span class="ap-stat-label">{esc(label)}</span>{icon_html}</div>'
        f'<div class="ap-stat-value">{esc(value)}</div><div class="ap-stat-note">{esc(note)}</div></div>'
    )


def stat_row(cards: list[tuple]) -> None:
    columns = st.columns(len(cards))
    for column, card in zip(columns, cards):
        column.markdown(stat_card(*card), unsafe_allow_html=True)


def focus_tile(icon: str, count: object, title: str, body: str, tone: str = "teal") -> str:
    background, colour, border = TONES.get(tone, TONES["teal"])
    return (
        f'<div class="ap-focus" style="border-top:4px solid {border}"><div class="ap-focus-head">'
        f'<span class="ap-stat-icon" style="background:{background};color:{colour}">{esc(icon)}</span>'
        f'<span class="ap-focus-count">{esc(count)}</span></div>'
        f'<div class="ap-focus-title">{esc(title)}</div><div class="ap-focus-body">{esc(body)}</div></div>'
    )


def score_badge(score: int, band: str, tone: str) -> str:
    background, colour, border = TONES.get(tone, TONES["grey"])
    return f'<span class="ap-score" title="{esc(band)}" style="background:{background};color:{colour};border-color:{border}">{int(score)}</span>'


def funnel_html(rows: list[tuple[str, int]]) -> str:
    peak = max((value for _, value in rows), default=0) or 1
    parts = []
    previous = None
    for label, value in rows:
        rate = f"{round(100 * value / previous)}% of prev." if previous else "start"
        parts.append(
            f'<div class="ap-funnel-row"><span>{esc(label)}</span><span class="ap-funnel-track">'
            f'<span class="ap-funnel-fill" style="width:{max(2.0, 100 * value / peak):.1f}%"></span></span>'
            f'<span class="ap-funnel-value">{value}</span><span class="ap-funnel-rate">{rate}</span></div>'
        )
        previous = value or None
    return "".join(parts)


def dimension_bars(dimensions: dict) -> str:
    parts = []
    for item in dimensions.values():
        weight = item.get("weight", 0) or 0
        ratio = max(0.0, min(1.0, float(item.get("ratio", 0))))
        parts.append(
            f'<div class="ap-dim"><span>{esc(item.get("label", ""))} <small style="color:#8aa">· {weight}</small></span>'
            f'<span class="ap-dim-track"><span class="ap-dim-fill" style="width:{ratio * 100:.0f}%"></span></span>'
            f'<span style="text-align:right;font-weight:750">{item.get("points", 0):g}</span>'
            f'<span class="ap-dim-note">{esc(item.get("note", ""))}</span></div>'
        )
    return "".join(parts)


def heatmap_html(groups: dict[str, list[dict]], total_jobs: int) -> str:
    """groups: {group: [{skill, postings, has_cv_evidence, required_mentions}]}"""
    total_jobs = max(1, total_jobs)
    rows = []
    for group, skills in groups.items():
        cells = []
        for item in skills:
            share = item["postings"] / total_jobs
            alpha = 0.12 + 0.78 * min(1.0, share * 2.5)
            if item["has_cv_evidence"]:
                style = f"background:rgba(22,135,127,{alpha:.2f});border-color:#16877f;color:{'#fff' if alpha > .55 else '#0f4d47'}"
                mark = "✓"
            else:
                style = f"background:rgba(214,91,79,{alpha:.2f});border-color:#d65b4f;border-style:dashed;color:{'#fff' if alpha > .55 else '#7c2420'}"
                mark = "△"
            required = f" · {item['required_mentions']} req." if item.get("required_mentions") else ""
            cells.append(
                f'<span class="ap-heat-cell" style="{style}" title="{esc(item["skill"])}: {item["postings"]} posting(s)">'
                f'{mark} {esc(item["skill"])}<small>{round(share * 100)}% of postings{required}</small></span>'
            )
        if cells:
            rows.append(f'<div class="ap-heat-row"><div class="ap-heat-group">{esc(group)}</div><div class="ap-heat-cells">{"".join(cells)}</div></div>')
    legend = (
        '<div class="ap-legend"><span><i style="background:#16877f"></i>CV evidence found</span>'
        '<span><i style="background:#d65b4f"></i>No CV phrase · evidence gap</span>'
        '<span>Darker = mentioned in more postings</span></div>'
    )
    return legend + ("".join(rows) or '<p class="ap-note">No catalogued skills found in these postings yet.</p>')


def usage_bar(percent: float | None, tone_by_level: bool = True) -> str:
    if percent is None:
        return ""
    raw = max(0.0, float(percent))
    value = min(100.0, raw)
    colour = "#16877f" if raw < 60 else "#d6a21e" if raw < 90 else "#d65b4f"
    return f'<span class="ap-usage-bar"><span style="width:{value:.0f}%;background:{colour}"></span></span>'
