"""Generate dashboard.html (self-contained) from data/city_resources.db.

Run:  python -I build_dashboard.py
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "city_resources.db"
OUT = ROOT / "dashboard.html"


def rows(con, sql):
    return pd.read_sql_query(sql, con).to_dict(orient="records")


def main():
    con = sqlite3.connect(DB)
    meta = dict(con.execute("select key, value from meta").fetchall())
    fresh = rows(con, "select * from source_freshness order by newest desc")
    cov = rows(con, "select * from need_coverage")
    claims = rows(con, "select * from gap_claims")
    access = rows(con, "select * from access_attempts")
    ext = rows(con, "select * from external_sources")
    prov = rows(con, "select p.*, s.name, s.status from provenance p left join sources s using(source_id) order by p.derived_211 desc, s.name")         if con.execute("select 1 from sqlite_master where name='provenance'").fetchone() else []

    sh = pd.read_sql_query(
        "select occupancy_date d, sum(cast(occupied_beds as real)) ob, sum(cast(capacity_actual_bed as real)) cb, "
        "sum(cast(occupied_rooms as real)) orr, sum(cast(capacity_actual_room as real)) cr, "
        "sum(case when cast(unoccupied_beds as real)>0 or cast(unoccupied_rooms as real)>0 then 1 else 0 end) open_programs, "
        "count(*) programs from raw_tor_shelter_occupancy group by 1 order by 1", con)
    sh["beds"] = (100 * sh.ob / sh.cb).round(2)
    sh["rooms"] = (100 * sh.orr / sh.cr).round(2)
    shelter = sh[["d", "beds", "rooms", "open_programs", "programs"]].to_dict(orient="records")

    svc = pd.read_sql_query("select * from services", con)
    opp = pd.read_sql_query("select source_id, kind, is_toronto from opportunities", con)
    src_status = rows(con, "select source_id, name, status, row_count, notes from sources order by status, source_id")
    fh = con.execute("select count from raw_freehire_toronto where facet='total'").fetchone()
    reuse = {"fed_jobbank": "Yes - open licence", "ats_boards": "Yes - link to employer posting",
             "city_jobs": "Yes - link to City posting", "on_college_programs": "Yes - open licence",
             "tor_library_events": "Yes - open licence", "tor_rec_registered": "Yes - open licence",
             "tor_rec_dropin": "Yes - open licence", "tor_youth_employment": "Yes - open licence",
             "adzuna_toronto": "Attribution; licence for commercial use", "jooble_toronto": "Confirm with Jooble",
             "careerjet_toronto": "Affiliate terms"}
    names = {s["source_id"]: s["name"] for s in src_status}
    ot = opp[opp.is_toronto == 1].groupby(["kind", "source_id"]).size().reset_index(name="n").sort_values("n", ascending=False)
    opp_summary = [{"what": r.kind, "n": int(r.n), "source": names.get(r.source_id, r.source_id),
                    "reuse": reuse.get(r.source_id, "")} for r in ot.itertuples()]
    if fh:
        opp_summary.append({"what": "job posting (freehire aggregate, count only)", "n": int(fh[0]),
                            "source": "freehire.me API", "reuse": "Paid plan for product use"})
    st = svc[svc.is_toronto == 1].groupby("source_id").agg(
        n=("name", "size"), hours=("hours", lambda s: int(s.fillna("").str.len().gt(0).sum())),
        geo=("latitude", lambda s: int(s.notna().sum())), phone=("phone", lambda s: int(s.notna().sum())),
        need=("need", "first")).reset_index().sort_values("n", ascending=False)
    svc_summary = [{"source": names.get(r.source_id, r.source_id), "need": r.need, "n": int(r.n),
                    "hours": int(r.hours), "geo": int(r.geo), "phone": int(r.phone)} for r in st.itertuples()]
    tor = svc[(svc.is_toronto == 1) & (svc.get("is_duplicate", 0) == 0)]
    dupes = int(svc[(svc.is_toronto == 1)].get("is_duplicate", pd.Series(dtype=int)).sum())
    geo_city = int((tor.get("geo_source", pd.Series(dtype=str)) == "City address points").sum())
    web_hours = int((tor.get("hours_source", pd.Series(dtype=str)).fillna("").str.startswith("agency website")).sum())
    totals = {
        "sources": len(fresh),
        "rows": int(sum(f["rows"] or 0 for f in fresh)),
        "covered_needs": int(sum(1 for c in cov if c["status"] == "covered")),
        "needs": len(cov),
        "tor_services": int(len(tor)),
        "tor_hours": int(tor.hours.fillna("").str.len().gt(0).sum()),
        "tor_geo": int(tor.latitude.notna().sum()), "geo_city": geo_city, "dupes": dupes, "web_hours": web_hours,
        "tor_jobs": int(opp[(opp.is_toronto == 1) & opp.kind.str.startswith("job posting")].shape[0]),
        "tor_programs": int(opp[(opp.is_toronto == 1) & ~opp.kind.str.startswith("job posting")].shape[0]),
        "skipped": [s for s in src_status if s["status"] != "loaded"],
    }
    has_t = lambda t: con.execute("select 1 from sqlite_master where name=?", (t,)).fetchone() is not None
    health = {
        "status": rows(con, "select status, count(*) n from link_status group by 1 order by 2 desc") if has_t("link_status") else [],
        "suppressed": con.execute("select count(*) from suppressions").fetchone()[0] if has_t("suppressions") else 0,
        "archived": rows(con, "select source_id, count(*) n from services_archived group by 1 order by 2 desc") if has_t("services_archived") else [],
        "sample": rows(con, "select name, source_id, website, archive_reason from services_archived where is_toronto=1 order by random() limit 12") if has_t("services_archived") else [],
        "flagged": int(svc.get("website_status", pd.Series(dtype=str)).fillna("").str.startswith("website broken").sum()),
        "last_check": con.execute("select max(checked_at) from link_checks").fetchone()[0] if has_t("link_checks") else None,
    }
    data = dict(meta=meta, fresh=fresh, cov=cov, claims=claims, access=access, ext=ext, prov=prov, health=health,
                shelter=shelter, opp=opp_summary, svc=svc_summary, totals=totals, src_status=src_status)
    html = TEMPLATE.replace("/*__DATA__*/null", json.dumps(data, default=str))
    OUT.write_text(html, encoding="utf-8")
    print("wrote", OUT, f"({len(html)//1024} KB)")


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>City Resources - data collection dashboard</title>
<style>
.viz-root{color-scheme:light;--page:#f9f9f9;--surface-1:#ffffff;--text-primary:#191919;--text-secondary:#666666;
 --grid:#e7e7e7;--axis:#c2c2c2;--border:rgba(11,11,11,.10);--series-1:#257de0;--series-2:#f47230;
 --good:#0aac23;--warning:#fbb315;--serious:#f18a59;--critical:#dc3c3d;--chip-ink:#ffffff;--chip-ink-warn:#0b0b0b;--accent-wash:#eef5fd}
@media (prefers-color-scheme: dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;--page:#0b0b0b;--surface-1:#191919;
 --text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);--series-1:#338ced;--series-2:#e76624;--accent-wash:#14243a}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--page:#0b0b0b;--surface-1:#191919;--text-primary:#efefef;--text-secondary:#9c9c9c;
 --grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);--series-1:#338ced;--series-2:#e76624;--accent-wash:#14243a}
*{box-sizing:border-box}
body{margin:0}
.viz-root{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--page);color:var(--text-primary);min-height:100vh;padding:28px 32px 60px;line-height:1.45}
.wrap{max-width:1180px;margin:0 auto}
h1{font-size:24px;margin:0 0 4px} h2{font-size:17px;margin:0 0 4px} .sub{color:var(--text-secondary);font-size:13px;margin:0 0 14px}
.card{background:var(--surface-1);border:1px solid var(--border);border-radius:12px;padding:20px 22px;margin:18px 0}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;margin:18px 0}
.tile{background:var(--surface-1);border:1px solid var(--border);border-radius:12px;padding:16px 18px}
.tile .v{font-size:28px;font-weight:650} .tile .l{font-size:12.5px;color:var(--text-secondary)}
.verdict{background:var(--accent-wash);border-color:transparent}
.verdict p{margin:6px 0} .verdict ul{margin:8px 0 0 18px;padding:0} .verdict li{margin:4px 0}
table{border-collapse:collapse;width:100%;font-size:13px}
th{text-align:left;color:var(--text-secondary);font-weight:600;border-bottom:1px solid var(--axis);padding:7px 8px;vertical-align:bottom}
td{border-bottom:1px solid var(--grid);padding:7px 8px;vertical-align:top}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
a{color:var(--series-1)}
.chip{display:inline-flex;align-items:center;gap:5px;border-radius:999px;padding:1px 9px 1px 7px;font-size:12px;font-weight:600;white-space:nowrap;color:var(--chip-ink)}
.chip.good{background:var(--good)} .chip.warning{background:var(--warning);color:var(--chip-ink-warn)} .chip.serious{background:var(--serious);color:var(--chip-ink-warn)} .chip.critical{background:var(--critical)}
.chip.neutral{background:transparent;color:var(--text-secondary);border:1px solid var(--axis)}
.legend{display:flex;gap:18px;font-size:12.5px;color:var(--text-secondary);margin:4px 0 8px;flex-wrap:wrap}
.legend span{display:inline-flex;align-items:center;gap:6px} .sw{width:14px;height:3px;border-radius:2px;display:inline-block}
.dotsw{width:10px;height:10px;border-radius:50%;display:inline-block}
svg text{font-family:inherit}
#tip{position:fixed;pointer-events:none;background:var(--surface-1);color:var(--text-primary);border:1px solid var(--border);
 box-shadow:0 4px 16px rgba(0,0,0,.12);border-radius:8px;padding:8px 10px;font-size:12.5px;display:none;z-index:9;max-width:320px}
details summary{cursor:pointer;color:var(--text-secondary);font-size:12.5px;margin-top:8px}
.scroll{max-height:360px;overflow:auto}
.toggle{float:right;font-size:12px;border:1px solid var(--axis);background:transparent;color:var(--text-secondary);border-radius:6px;padding:3px 8px;cursor:pointer}
.small{font-size:12px;color:var(--text-secondary)}
</style>
</head>
<body>
<div class="viz-root"><div class="wrap">
<button class="toggle" id="theme">Toggle dark mode</button>
<h1>City Resources - what we've collected</h1>
<p class="sub" id="asof"></p>

<div class="tiles" id="tiles"></div>

<div class="card verdict" id="verdict"></div>

<div class="card">
 <h2>How recent is each source?</h2>
 <p class="sub">Line spans the oldest to newest record; the dot marks the newest. Sources without per-record dates show the publisher's last update.</p>
 <div class="legend" id="freshLegend"></div>
 <div id="freshChart"></div>
</div>

<div class="card">
 <h2>Coverage by need, without 211 (Toronto)</h2>
 <p class="sub">Current = source updated within the last 12 months. Counts are Toronto service locations from public sources.</p>
 <div id="covTable"></div>
</div>

<div class="card">
 <h2>Service locations by source (Toronto)</h2>
 <p class="sub">How complete each source is: share of locations with hours, coordinates and phone numbers.</p>
 <div id="svcTable"></div>
</div>

<div class="card">
 <h2>Gap claims checked against the data</h2>
 <div id="claimsTable"></div>
</div>

<div class="card">
 <h2>Shelter occupancy, Toronto (daily, 4 a.m. snapshot)</h2>
 <p class="sub">Share of actual capacity occupied. The only free availability feed found for any need.</p>
 <div class="legend"><span><i class="sw" style="background:var(--series-1)"></i>Bed-based programs</span><span><i class="sw" style="background:var(--series-2)"></i>Room-based programs</span></div>
 <div id="shelterChart"></div>
 <details><summary>View as table (monthly averages)</summary><div class="scroll" id="shelterTable"></div></details>
</div>

<div class="card">
 <h2>Jobs and programs collected (Toronto)</h2>
 <div id="oppTable"></div>
 <div id="keyNote" class="small" style="margin-top:8px"></div>
</div>

<div class="card">
 <h2>Job and directory APIs evaluated</h2>
 <p class="sub">Open-source projects, commercial APIs and data sources considered for reuse.</p>
 <div class="scroll" style="max-height:520px" id="extTable"></div>
</div>

<div class="card">
 <h2>Blocked, excluded or not collected</h2>
 <div id="accessTable"></div>
</div>

<div class="card">
 <h2>Website health and archive</h2>
 <p class="sub">Agency websites are checked twice per run. Dead sites are archived permanently for directory-type sources and flagged for current official sources; archived listings are filtered out on every rebuild.</p>
 <div id="healthBox"></div>
</div>

<div class="card">
 <h2>Where each source's data comes from</h2>
 <p class="sub">Provenance of every source: the publisher's own origin, how it is collected and checked, and whether it is derived from 211 (excluded by project decision).</p>
 <div class="scroll" style="max-height:560px" id="provTable"></div>
</div>

<div class="card">
 <h2>Source catalog</h2>
 <div class="scroll" style="max-height:520px" id="catTable"></div>
</div>
<p class="small">Generated by build_dashboard.py from data/city_resources.db. Re-run collect.py, normalize.py, build_dashboard.py to refresh. Sources marked 'public locator' are not open-licensed: ask the publisher before reusing them in a product.</p>
</div>
<div id="tip"></div>
</div>
<script>
const D = /*__DATA__*/null;
const $ = id => document.getElementById(id);
const fmt = n => (n==null||n==='')?'':Number(n).toLocaleString('en-CA');
const esc = s => String(s??'').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
if(location.hash==='#light'||location.hash==='#dark')document.documentElement.dataset.theme=location.hash.slice(1);
const tip = $('tip');
function showTip(e, html){tip.innerHTML=html;tip.style.display='block';const x=Math.min(e.clientX+14,innerWidth-340);tip.style.left=x+'px';tip.style.top=(e.clientY+14)+'px'}
function hideTip(){tip.style.display='none'}
$('theme').onclick=()=>{const r=document.documentElement;const dark=r.dataset.theme==='dark'||(!r.dataset.theme&&matchMedia('(prefers-color-scheme: dark)').matches);r.dataset.theme=dark?'light':'dark'};

const FRESH = {"current (<=1 month)":["good","✓","Current"],"recent (<=1 year)":["warning","●","Within a year"],
  "aging (1-3 years)":["serious","▲","1-3 years old"],"stale (>3 years)":["critical","✕","Over 3 years old"],"unknown":["neutral","?","Unknown"]};
const chip = (cls, icon, label) => `<span class="chip ${cls}"><span aria-hidden="true">${icon}</span>${esc(label)}</span>`;
function freshChip(f){const [c,i,l]=FRESH[f]||FRESH.unknown;return chip(c,i,l)}
function verdictChip(v){const t=String(v);const cls=t.startsWith('TRUE')?'good':t.startsWith('FALSE')?'critical':(t.startsWith('PARTLY')||t.startsWith('CORRECTED'))?'warning':'neutral';
  const icon={good:'✓',critical:'✕',warning:'◐',neutral:'?'}[cls];return chip(cls,icon,t.split(' - ')[0])+`<div class="small" style="margin-top:3px">${esc(t.split(' - ').slice(1).join(' - '))}</div>`}
function table(cols, data){return `<table><thead><tr>${cols.map(c=>`<th class="${c.num?'num':''}">${c.h}</th>`).join('')}</tr></thead><tbody>${
  data.map(r=>`<tr>${cols.map(c=>`<td class="${c.num?'num':''}">${c.f?c.f(r):esc(r[c.k])}</td>`).join('')}</tr>`).join('')}</tbody></table>`}

// header + tiles
const T=D.totals;
$('asof').textContent=`Data as of ${D.meta.as_of} · built ${D.meta.built_at.replace('T',' ')} · ${T.sources} sources loaded · 211 data: ${D.meta.uses_211==='yes'?'included':'not used'}`;
$('tiles').innerHTML=[
 [fmt(T.rows),'rows collected from '+T.sources+' sources'],
 [`${T.covered_needs} of ${T.needs}`,'need categories with current Toronto locations (no 211)'],
 [fmt(T.tor_services),'unique Toronto service locations'],
 [fmt(T.tor_hours),`with hours (${fmt(T.web_hours)} auto-read from agency sites)`],
 [`${Math.round(100*T.tor_geo/Math.max(1,T.tor_services))}%`,`with coordinates (${fmt(T.geo_city)} added from City address points)`],
 [fmt(T.dupes),'Toronto duplicates merged across sources'],
 [fmt(T.tor_jobs),'current Toronto job postings'],
 [fmt(T.tor_programs),'Toronto programs, courses and drop-ins'],
].map(([v,l])=>`<div class="tile"><div class="v">${v}</div><div class="l">${l}</div></div>`).join('');

// verdict
const byStatus=st=>D.cov.filter(c=>c.status===st).map(c=>c.label);
const sh=D.shelter[D.shelter.length-1];
const hrsPct=Math.round(100*T.tor_hours/Math.max(1,T.tor_services));
const thin=D.cov.filter(c=>c.status==='covered').sort((a,b)=>a.current_toronto-b.current_toronto).slice(0,4).map(c=>`${c.label} (${fmt(c.current_toronto)})`);
const gaps=byStatus('none'), part=byStatus('partial'), old=byStatus('stale');
$('verdict').innerHTML=`<h2>Running without 211: what the public data covers</h2>
<p><b>${T.covered_needs===T.needs?`Every need category now has current Toronto locations.`:`${T.covered_needs} of ${T.needs} need categories have current Toronto locations.`}</b> ${fmt(T.tor_services)} unique locations, ${hrsPct}% with hours. Breadth is no longer the gap; depth is.</p>
<ul>
${gaps.length?`<li><b>Nothing public found:</b> ${esc(gaps.join(', '))}.</li>`:''}
${part.length?`<li><b>Partial:</b> ${esc(part.join(', '))}.</li>`:''}${old.length?`<li><b>Only old data:</b> ${esc(old.join(', '))}.</li>`:''}
<li><b>Thinnest categories:</b> ${esc(thin.join(', '))}.</li>
<li><b>Still missing almost everywhere:</b> current eligibility rules, how-to-refer steps and intake status. No public source carries them reliably; they come from agencies.</li>
<li><b>Verification age:</b> Navigi listings (the largest directory) were mostly verified in 2022; those over two years old are not counted as current.</li>
<li><b>Live availability:</b> shelters only (${fmt(sh.open_programs)} of ${fmt(sh.programs)} programs had space on ${sh.d}).</li>
<li><b>Jobs and programs:</b> ${fmt(T.tor_jobs)} current Toronto postings and ${fmt(T.tor_programs)} programs, courses, events and drop-ins.</li>
</ul>`;

// freshness timeline
(function(){
 const rowsF=D.fresh.slice().sort((a,b)=>String(b.newest).localeCompare(String(a.newest)));
 const W=1100,L=330,R=150,rh=26,top=24,H=top+rowsF.length*rh+30;
 const t0=Date.parse('2012-01-01'),t1=Date.parse('2027-03-01');
 const x=d=>L+(Date.parse(d)-t0)/(t1-t0)*(W-L-R);
 let s=`<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Freshness timeline of collected sources">`;
 for(let y=2012;y<=2027;y+=1){const xx=x(y+'-01-01');s+=`<line x1="${xx}" x2="${xx}" y1="${top-6}" y2="${H-26}" stroke="var(--grid)" stroke-width="1"/>`;
  if(y%2===0||y===2027)s+=`<text x="${xx}" y="${H-10}" font-size="11" fill="var(--text-secondary)" text-anchor="middle">${y}</text>`}
 rowsF.forEach((r,i)=>{const y=top+i*rh+rh/2;const [cls]=FRESH[r.freshness]||FRESH.unknown;
  const nm=r.name.length>46?r.name.slice(0,45)+'…':r.name;
  s+=`<text x="${L-12}" y="${y+4}" font-size="12" fill="var(--text-primary)" text-anchor="end">${esc(nm)}</text>`;
  if(r.oldest&&r.newest&&r.oldest!==r.newest)s+=`<line x1="${x(r.oldest)}" x2="${x(r.newest)}" y1="${y}" y2="${y}" stroke="var(--axis)" stroke-width="2" stroke-linecap="round"/>`;
  if(r.newest){s+=`<circle cx="${x(r.newest)}" cy="${y}" r="6" fill="var(--${cls==='neutral'?'axis':cls})" stroke="var(--surface-1)" stroke-width="2"/>`;
   s+=`<text x="${x(r.newest)+12}" y="${y+4}" font-size="11.5" fill="var(--text-secondary)">${esc(String(r.newest).slice(0,10))}</text>`}
  s+=`<rect class="hit" data-i="${i}" x="0" y="${y-rh/2}" width="${W}" height="${rh}" fill="transparent"/>`});
 s+='</svg>';$('freshChart').innerHTML=s;
 $('freshLegend').innerHTML=Object.entries(FRESH).filter(([k])=>k!=='unknown').map(([k,[c,i,l]])=>`<span><i class="dotsw" style="background:var(--${c})"></i>${i} ${l}</span>`).join('');
 $('freshChart').querySelectorAll('.hit').forEach(el=>{const r=rowsF[+el.dataset.i];
  el.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.name)}</b><br>${fmt(r.rows)} rows · newest ${esc(String(r.newest).slice(0,10))}${r.oldest?` · oldest ${esc(String(r.oldest).slice(0,10))}`:''}<br>${esc(r.date_basis)} · ${esc(r.update_frequency||'')}<br>${freshChip(r.freshness)}`));
  el.addEventListener('mouseleave',hideTip)});
})();

// coverage table
const STATUS={covered:['good','✓','Covered'],partial:['warning','◐','Partial'],stale:['serious','▲','Old data only'],none:['critical','✕','None found']};
$('covTable').innerHTML=table([
 {h:'Need',k:'label'},
 {h:'Status',f:r=>chip(...(STATUS[r.status]||STATUS.none))},
 {h:'Current locations',num:1,f:r=>fmt(r.current_toronto)},
 {h:'With hours',num:1,f:r=>r.with_hours?fmt(r.with_hours):''},
 {h:'Live availability',num:1,f:r=>r.with_live_availability?fmt(r.with_live_availability):''},
 {h:'Current jobs / programs',num:1,f:r=>r.current_opportunities?fmt(r.current_opportunities):''},
 {h:'Detail',f:r=>`<span class="small">${esc(r.verdict)}</span>`},
],D.cov);
const pct=(a,b)=>b?Math.round(100*a/b)+'%':'';
const NL=Object.fromEntries(D.cov.map(c=>[c.need,c.label]));
$('svcTable').innerHTML=table([{h:'Source',k:'source'},{h:'Need',f:r=>esc(NL[r.need]||r.need)},{h:'Locations',num:1,f:r=>fmt(r.n)},
 {h:'Hours',num:1,f:r=>pct(r.hours,r.n)},{h:'Coordinates',num:1,f:r=>pct(r.geo,r.n)},{h:'Phone',num:1,f:r=>pct(r.phone,r.n)}],D.svc);

$('claimsTable').innerHTML=table([{h:'Claim',k:'claim'},{h:'Evidence',k:'evidence'},{h:'Verdict',f:r=>verdictChip(r.verdict)}],D.claims);

// shelter chart
(function(){
 const S=D.shelter.filter(r=>r.beds!=null&&r.rooms!=null);
 const W=1100,H=300,L=48,R=110,T=16,B=30;
 const xs=S.map(r=>Date.parse(r.d));const t0=Math.min(...xs),t1=Math.max(...xs);
 const vals=S.flatMap(r=>[r.beds,r.rooms]);const y0=Math.floor(Math.min(...vals)/2)*2,y1=100;
 const x=t=>L+(t-t0)/(t1-t0)*(W-L-R),y=v=>T+(y1-v)/(y1-y0)*(H-T-B);
 let s=`<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Daily shelter occupancy rate, beds and rooms">`;
 for(let v=y0;v<=y1;v+=2){s+=`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grid)"/><text x="${L-8}" y="${y(v)+4}" font-size="11" fill="var(--text-secondary)" text-anchor="end">${v}%</text>`}
 const months=[...new Set(S.map(r=>r.d.slice(0,7)))];months.forEach((m,i)=>{if(i%2)return;const xx=x(Date.parse(m+'-01'));if(xx<L)return;
  s+=`<text x="${xx}" y="${H-10}" font-size="11" fill="var(--text-secondary)" text-anchor="middle">${new Date(m+'-15').toLocaleString('en-CA',{month:'short',year:'2-digit'})}</text>`});
 const path=k=>S.map((r,i)=>(i?'L':'M')+x(Date.parse(r.d)).toFixed(1)+','+y(r[k]).toFixed(1)).join('');
 s+=`<path d="${path('beds')}" fill="none" stroke="var(--series-1)" stroke-width="2"/><path d="${path('rooms')}" fill="none" stroke="var(--series-2)" stroke-width="2"/>`;
 const last=S[S.length-1];
 s+=`<text x="${W-R+8}" y="${y(last.beds)+4}" font-size="12" fill="var(--text-primary)">Beds ${last.beds.toFixed(1)}%</text>`;
 s+=`<text x="${W-R+8}" y="${y(last.rooms)+(Math.abs(y(last.rooms)-y(last.beds))<14?18:4)}" font-size="12" fill="var(--text-primary)">Rooms ${last.rooms.toFixed(1)}%</text>`;
 s+=`<line id="xh" x1="0" x2="0" y1="${T}" y2="${H-B}" stroke="var(--axis)" visibility="hidden"/><circle id="hb" r="4.5" fill="var(--series-1)" stroke="var(--surface-1)" stroke-width="2" visibility="hidden"/><circle id="hr" r="4.5" fill="var(--series-2)" stroke="var(--surface-1)" stroke-width="2" visibility="hidden"/>`;
 s+=`<rect id="hov" x="${L}" y="${T}" width="${W-L-R}" height="${H-T-B}" fill="transparent"/></svg>`;
 $('shelterChart').innerHTML=s;
 const svg=$('shelterChart').querySelector('svg');const hov=svg.querySelector('#hov');
 hov.addEventListener('mousemove',e=>{const pt=svg.createSVGPoint();pt.x=e.clientX;pt.y=e.clientY;const p=pt.matrixTransform(svg.getScreenCTM().inverse());
  const t=t0+(p.x-L)/(W-L-R)*(t1-t0);let best=0,bd=1e18;S.forEach((r,i)=>{const d=Math.abs(Date.parse(r.d)-t);if(d<bd){bd=d;best=i}});const r=S[best];const xx=x(Date.parse(r.d));
  for(const [id,yy] of [['xh',null],['hb',y(r.beds)],['hr',y(r.rooms)]]){const el=svg.querySelector('#'+id);el.setAttribute('visibility','visible');if(id==='xh'){el.setAttribute('x1',xx);el.setAttribute('x2',xx)}else{el.setAttribute('cx',xx);el.setAttribute('cy',yy)}}
  showTip(e,`<b>${r.d}</b><br><span style="color:var(--series-1)">■</span> Beds ${r.beds.toFixed(1)}% occupied<br><span style="color:var(--series-2)">■</span> Rooms ${r.rooms.toFixed(1)}% occupied<br>${fmt(r.open_programs)} of ${fmt(r.programs)} programs had space`)});
 hov.addEventListener('mouseleave',()=>{hideTip();svg.querySelectorAll('#xh,#hb,#hr').forEach(el=>el.setAttribute('visibility','hidden'))});
 const byM={};S.forEach(r=>{const m=r.d.slice(0,7);(byM[m]=byM[m]||[]).push(r)});
 $('shelterTable').innerHTML=table([{h:'Month',k:'m'},{h:'Beds occupied',num:1,f:r=>r.b+'%'},{h:'Rooms occupied',num:1,f:r=>r.r+'%'},{h:'Avg programs with space',num:1,k:'o'}],
  Object.entries(byM).reverse().map(([m,a])=>({m,b:(a.reduce((s,r)=>s+r.beds,0)/a.length).toFixed(1),r:(a.reduce((s,r)=>s+r.rooms,0)/a.length).toFixed(1),o:Math.round(a.reduce((s,r)=>s+r.open_programs,0)/a.length)})));
})();

$('oppTable').innerHTML=table([{h:'What',k:'what'},{h:'Count',num:1,f:r=>fmt(r.n)},{h:'Source',k:'source'},{h:'Reusable in a product?',k:'reuse'}],D.opp);
const sk=T.skipped.filter(x=>x.status==='skipped');
$('keyNote').innerHTML=sk.length?`Not run (no key yet): ${sk.map(x=>`<b>${esc(x.name)}</b>`).join(', ')}. Add keys to .env (see .env.example) and re-run collect.py.`:'';

const extCls=v=>{const t=String(v);return t.startsWith('USE')?['good','✓','Use']:t.startsWith('TRY')||t.startsWith('PARTNER')||t.startsWith('ASK')||t.startsWith('NEEDED')?['warning','◐',t.split(' ')[0][0]+t.split(' ')[0].slice(1).toLowerCase()]:t.startsWith('SKIP')?['critical','✕','Skip']:['neutral','?',t.split(' ')[0][0]+t.split(' ')[0].slice(1).toLowerCase()]};
$('extTable').innerHTML=table([{h:'Source',f:r=>`<a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.name)}</a><div class="small">${esc(r.kind)}</div>`},
 {h:'Access',k:'access'},{h:'Licence / terms',k:'licence_or_terms'},{h:'Canada coverage',k:'canada_coverage'},{h:'Tested',k:'tested'},
 {h:'Verdict',f:r=>chip(...extCls(r.verdict))+`<div class="small" style="margin-top:3px">${esc(String(r.verdict).replace(/^[A-Z]+( -)? ?/,''))}</div>`}],D.ext);

const accCls={key_required:['warning','🔑','Key required'],blocked:['critical','✕','Blocked'],gone:['critical','✕','Gone'],partnership:['warning','◐','Partnership'],not_public:['serious','▲','Not public'],retired:['serious','▲','Retired'],not_collected:['neutral','?','Not collected'],excluded:['neutral','⊘','Excluded (211)']};
$('accessTable').innerHTML=table([{h:'Route',f:r=>`<a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.route)}</a>`},{h:'Result',f:r=>chip(...(accCls[r.result]||['neutral','?',r.result]))},{h:'Detail',k:'detail'},{h:'Checked',num:1,k:'checked_on'}],D.access);

(function(){const H=D.health;if(!H||!H.status.length){$('healthBox').innerHTML='<p class="small">Not checked yet: run check_links.py.</p>';return}
 const SC={ok:['good','✓','Live'],unreachable:['warning','◐','Unreachable (watching)'],dead:['critical','✕','Dead'],'restored by hand':['neutral','↺','Restored']};
 $('healthBox').innerHTML=`<p class="small">Last check: ${esc(String(H.last_check||'').replace('T',' '))} · ${fmt(H.suppressed)} websites on the permanent suppression list · ${fmt(H.flagged)} listings kept but flagged "website broken"</p>`+
 table([{h:'Website status',f:r=>chip(...(SC[r.status]||['neutral','?',r.status]))},{h:'Sites',num:1,f:r=>fmt(r.n)}],H.status)+
 (H.archived.length?`<h3 style="font-size:14px;margin:16px 0 6px">Archived listings by source</h3>`+table([{h:'Source',k:'source_id'},{h:'Archived',num:1,f:r=>fmt(r.n)}],H.archived):'')+
 (H.sample.length?`<details><summary>Sample of archived Toronto listings</summary>`+table([{h:'Listing',k:'name'},{h:'Source',k:'source_id'},{h:'Website',f:r=>`<span class="small">${esc(r.website)}</span>`},{h:'Reason',k:'archive_reason'}],H.sample)+`</details>`:'');})();
const P211={no:['good','✓','Not 211'],yes:['critical','✕','211-derived'],unknown:['warning','?','Unknown']};
$('provTable').innerHTML=D.prov.length?table([{h:'Source',f:r=>`<a href="${esc(r.evidence)}" target="_blank" rel="noopener">${esc(r.name||r.source_id)}</a>${r.status&&r.status!=='loaded'?`<div class="small">${esc(r.status)}</div>`:''}`},
 {h:'Where its data comes from',k:'origin'},{h:'How collected',k:'how_collected'},{h:'Checked by',k:'verification'},{h:'Updates',k:'cadence'},
 {h:'211?',f:r=>chip(...(P211[r.derived_211]||P211.unknown))}],D.prov):'';
const failed=D.src_status.filter(x=>x.status!=='loaded').map(x=>({name:x.name,category:x.status,rows:null,newest:'',freshness:'unknown',licence:x.notes,landing_url:'#'}));
$('catTable').innerHTML=table([{h:'Source',f:r=>r.landing_url&&r.landing_url!=='#'?`<a href="${esc(r.landing_url)}" target="_blank" rel="noopener">${esc(r.name)}</a>`:esc(r.name)},{h:'Type / status',k:'category'},{h:'Rows',num:1,f:r=>fmt(r.rows)},
 {h:'Newest record',f:r=>esc(String(r.newest??'').slice(0,10))},{h:'Freshness',f:r=>r.rows==null?'':freshChip(r.freshness)},{h:'Licence / note',k:'licence'}],D.fresh.concat(failed));
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
