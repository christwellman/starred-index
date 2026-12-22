#!/usr/bin/env python3
"""Build a ranked index of a GitHub user's starred repos.

Leaves out repos the user owns, repos in orgs they belong to, and repos they
have contributed to (a PR they authored or a commit they authored, found
through GitHub search). Ranks the rest and writes docs/index.html.

Usage:
  GITHUB_TOKEN=... python3 build_index.py --user christwellman
  python3 build_index.py --user christwellman --input starred.json   # offline, from an export
"""
import argparse, datetime as dt, html, json, math, os, sys, time, urllib.request, urllib.parse

# ---- Scoring weights: tweak here ----
W_STARS = 0.50          # popularity, log-scaled against the most-starred repo in the list
W_ACTIVITY = 0.30       # how recently the repo was pushed to
W_STARRED = 0.20        # how recently you starred it
ACTIVITY_HALF_LIFE = 180  # days: a repo last pushed 180 days ago gets half the activity credit
STARRED_HALF_LIFE = 365   # days: a star from a year ago gets half the recency credit
ARCHIVED_ACTIVITY = 0.0   # archived repos get no activity credit
GROWTH_HOURS = 48         # "stars gained" compares against the newest snapshot at least this old
HISTORY_DAYS = 10         # snapshots older than this are dropped from history.json

API = "https://api.github.com"


def gh(path, accept="application/vnd.github+json"):
    url = path if path.startswith("http") else API + path
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "starred-index"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r), r.headers.get("Link", "")
        except urllib.error.HTTPError as e:
            if e.code in (403, 429) and attempt < 3:  # rate limit: wait and retry
                time.sleep(30 * (attempt + 1)); continue
            raise


def paged(path, accept="application/vnd.github+json"):
    sep = "&" if "?" in path else "?"
    page, out = 1, []
    while True:
        data, _ = gh(f"{path}{sep}per_page=100&page={page}", accept)
        items = data["items"] if isinstance(data, dict) else data
        out.extend(items)
        if len(items) < 100 or (isinstance(data, dict) and len(out) >= min(data.get("total_count", 0), 1000)):
            return out
        page += 1
        if isinstance(data, dict):
            time.sleep(2.5)  # search API allows ~30 requests a minute


def load_stars(user, input_file):
    if input_file:
        with open(input_file) as f:
            data = json.load(f)
        if data and isinstance(data[0], list):  # concatenated pages
            data = [x for page in data for x in page]
        return data
    return paged(f"/users/{user}/starred", "application/vnd.github.star+json")


def contributed_repos(user):
    """Full names of repos where the user authored a PR or a commit."""
    names = set()
    for it in paged("/search/issues?q=" + urllib.parse.quote(f"author:{user} type:pr")):
        names.add(it["repository_url"].split("/repos/", 1)[1].lower())
    try:
        for it in paged("/search/commits?q=" + urllib.parse.quote(f"author:{user}")):
            names.add(it["repository"]["full_name"].lower())
    except Exception as e:  # commit search can be flaky; PR search still counts
        print("commit search skipped:", e, file=sys.stderr)
    return names


def days_since(ts, now):
    if not ts:
        return 10_000
    return max(0.0, (now - dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))).total_seconds() / 86400)


def decay(days, half_life):
    return 0.5 ** (days / half_life)


def rank(stars, user, orgs, contributed, now):
    kept, dropped = [], {"owned": 0, "org": 0, "contributed": 0}
    for s in stars:
        r, starred_at = (s["repo"], s.get("starred_at")) if "repo" in s else (s, None)
        owner = r["owner"]["login"].lower()
        if owner == user.lower():
            dropped["owned"] += 1; continue
        if owner in orgs:
            dropped["org"] += 1; continue
        if r["full_name"].lower() in contributed:
            dropped["contributed"] += 1; continue
        kept.append((r, starred_at))
    max_log = max([math.log10(r["stargazers_count"] + 1) for r, _ in kept] or [1]) or 1
    rows = []
    for r, starred_at in kept:
        s_pop = math.log10(r["stargazers_count"] + 1) / max_log
        s_act = ARCHIVED_ACTIVITY if r.get("archived") else decay(days_since(r.get("pushed_at"), now), ACTIVITY_HALF_LIFE)
        s_new = decay(days_since(starred_at, now), STARRED_HALF_LIFE) if starred_at else 0.5
        score = 100 * (W_STARS * s_pop + W_ACTIVITY * s_act + W_STARRED * s_new)
        rows.append({
            "name": r["full_name"], "url": r["html_url"],
            "desc": (r.get("description") or "").strip(),
            "stars": r["stargazers_count"], "score": round(score, 1),
            "pushed": (r.get("pushed_at") or "")[:10], "starred": (starred_at or "")[:10],
            "archived": bool(r.get("archived")), "lang": r.get("language") or "",
            "topics": r.get("topics") or [],
        })
    rows.sort(key=lambda x: -x["score"])
    for i, x in enumerate(rows, 1):
        x["rank"] = i
    return rows, dropped


def ts(t):
    return dt.datetime.fromisoformat(t)


def add_growth(rows, path, now):
    """Set row["gain"] from star snapshots in history.json, add today's snapshot. Returns hours covered."""
    try:
        with open(path) as f:
            history = json.load(f)
    except FileNotFoundError:
        history = {}
    old = [t for t in history if ts(t) <= now - dt.timedelta(hours=GROWTH_HOURS - 1)]
    base_t = max(old, key=ts) if old else min(history, key=ts, default=None)  # until 48h of history exists, use the oldest
    base = history.get(base_t, {})
    for r in rows:
        r["gain"] = r["stars"] - base[r["name"]] if r["name"] in base else None
    history[now.isoformat(timespec="seconds")] = {r["name"]: r["stars"] for r in rows}
    history = {t: v for t, v in history.items() if ts(t) >= now - dt.timedelta(days=HISTORY_DAYS)}
    with open(path, "w") as f:
        json.dump(dict(sorted(history.items())), f, indent=0, sort_keys=True)
    return round((now - ts(base_t)).total_seconds() / 3600) if base_t else None


PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Starred repos, ranked</title>
<style>
:root{color-scheme:light dark;--fg:#1f2328;--muted:#656d76;--line:#d0d7de;--bg:#fff;--chip:#f6f8fa;--link:#0969da}
@media(prefers-color-scheme:dark){:root{--fg:#e6edf3;--muted:#8d96a0;--line:#30363d;--bg:#0d1117;--chip:#161b22;--link:#4493f8}}
body{margin:0;font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:var(--fg);background:var(--bg)}
main{max-width:1000px;margin:0 auto;padding:28px 18px}
h1{font-size:24px;margin:0 0 4px}.sub{color:var(--muted);margin:0 0 14px}
details{background:var(--chip);border:1px solid var(--line);border-radius:8px;padding:10px 14px;margin-bottom:14px}
summary{cursor:pointer;font-weight:600}
.bar{display:flex;gap:8px}.bar input{flex:1}select{padding:9px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font:inherit;margin-bottom:12px}
mark{background:#fff3b0;color:inherit;border-radius:2px}@media(prefers-color-scheme:dark){mark{background:#5c4a00}}
input{width:100%;box-sizing:border-box;padding:9px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font:inherit;margin-bottom:12px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:9px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{cursor:pointer;user-select:none;white-space:nowrap;font-size:13px;color:var(--muted)}th:hover{color:var(--fg)}
td.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}th.n{text-align:right}
a{color:var(--link);text-decoration:none;font-weight:600}a:hover{text-decoration:underline}
.tops{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;margin-bottom:18px}
.tops section{border:1px solid var(--line);border-radius:8px;padding:10px 14px}.tops h2{font-size:15px;margin:0 0 6px}
.tops ol{margin:0;padding-left:22px}.tops li{margin:2px 0}
.tops .n{float:right;color:var(--muted);font-variant-numeric:tabular-nums}.up{color:#1a7f37}
.d{color:var(--muted)}.tag{font-size:11px;border:1px solid var(--line);border-radius:10px;padding:0 6px;margin-left:6px;color:var(--muted)}
</style></head><body><main>
<h1>Starred repos, ranked</h1>
<p class="sub">__COUNT__ repos you starred but don't own or contribute to. Updated __UPDATED__.</p>
<details><summary>How the ranking works</summary>
<p>Score out of 100 = __WS__% popularity (log of stars, scaled to the most-starred repo here) + __WA__% activity (last push, losing half its credit every __AH__ days; archived repos get none) + __WN__% how recently you starred it (half credit every __NH__ days).</p>
<p>Left out: __DROPPED__. "Contributed" means GitHub search finds a pull request or a commit you authored in that repo.</p></details>
<div class="tops"><section><h2>Most starred</h2><ol id="top"></ol></section>
<section><h2>Most stars gained, __GW__</h2><ol id="grow"></ol></section></div>
<div class="bar"><input id="q" type="search" placeholder="Search name, description, language or topic  ( / )" aria-label="Search" autofocus><select id="lang" aria-label="Language"><option value="">All languages</option></select></div>
<p class="sub" id="cnt"></p>
<table><thead><tr><th class="n" data-k="rank">Rank</th><th data-k="name">Repo</th><th data-k="desc">Description</th><th class="n" data-k="stars">Stars</th><th class="n" data-k="gain" title="Stars gained, __GW__">Gained</th></tr></thead><tbody id="b"></tbody></table>
</main><script>
const rows=__DATA__;let key="rank",asc=true;
const esc=s=>String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const langs=[...new Set(rows.map(r=>r.lang).filter(Boolean))].sort();
document.getElementById("lang").innerHTML+=langs.map(l=>`<option>${esc(l)}</option>`).join("");
const hay=r=>(r.name+" "+r.desc+" "+r.lang+" "+(r.topics||[]).join(" ")).toLowerCase();
const hl=(s,terms)=>{const low=s.toLowerCase();const m=new Array(s.length).fill(false);terms.forEach(w=>{let k=low.indexOf(w);while(w&&k>-1){for(let x=k;x<k+w.length;x++)m[x]=true;k=low.indexOf(w,k+1)}});let o="",on=false;for(let x=0;x<s.length;x++){if(m[x]!==on){o+=m[x]?"<mark>":"</mark>";on=m[x]}o+=esc(s[x])}return o+(on?"</mark>":"")};
function draw(){const terms=document.getElementById("q").value.toLowerCase().trim().split(/ +/).filter(Boolean);const lang=document.getElementById("lang").value;
const v=rows.filter(r=>(!lang||r.lang===lang)&&terms.every(w=>hay(r).includes(w))).sort((a,b)=>{const x=a[key]??-1,y=b[key]??-1;return (x<y?-1:x>y?1:0)*(asc?1:-1)});
document.getElementById("b").innerHTML=v.map(r=>`<tr title="Score ${r.score} · last push ${esc(r.pushed)} · starred ${esc(r.starred)}"><td class="n">${r.rank}</td><td><a href="${esc(r.url)}" target="_blank" rel="noopener">${hl(r.name,terms)}</a>${r.archived?'<span class="tag">archived</span>':''}</td><td class="d">${hl(r.desc,terms)}</td><td class="n">${r.stars.toLocaleString()}</td><td class="n up">${r.gain>0?"+"+r.gain.toLocaleString():""}</td></tr>`).join("");document.getElementById("cnt").textContent=(terms.length||lang)?`${v.length} of ${rows.length} repos match`:"";}
document.addEventListener("keydown",e=>{if(e.key==="/"&&document.activeElement.tagName!=="INPUT"){e.preventDefault();document.getElementById("q").focus()}});
document.getElementById("lang").onchange=draw;
document.querySelectorAll("th").forEach(th=>th.onclick=()=>{const k=th.dataset.k;asc=k===key?!asc:(k==="rank"||k==="name"||k==="desc");key=k;draw()});
document.getElementById("q").oninput=draw;draw();
const li=(r,n)=>`<li><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.name)}</a><span class="n${n[0]==="+"?" up":""}">${n}</span></li>`;
document.getElementById("top").innerHTML=[...rows].sort((a,b)=>b.stars-a.stars).slice(0,10).map(r=>li(r,r.stars.toLocaleString())).join("");
const g=rows.filter(r=>r.gain>0).sort((a,b)=>b.gain-a.gain).slice(0,10);
document.getElementById("grow").innerHTML=g.length?g.map(r=>li(r,"+"+r.gain.toLocaleString())).join(""):'<li class="d" style="list-style:none">Shows after the next daily run.</li>';
</script></body></html>"""


def render(rows, dropped, now, hours=None):
    d = ", ".join(f"{v} {k}" for k, v in dropped.items())
    rep = {"__COUNT__": str(len(rows)), "__UPDATED__": now.strftime("%b %d, %Y"),
           "__WS__": str(round(W_STARS * 100)), "__WA__": str(round(W_ACTIVITY * 100)),
           "__WN__": str(round(W_STARRED * 100)), "__AH__": str(ACTIVITY_HALF_LIFE),
           "__NH__": str(STARRED_HALF_LIFE), "__DROPPED__": html.escape(d),
           "__GW__": f"last {hours}h" if hours else "since last run",
           "__DATA__": json.dumps(rows).replace("</", "<\\/")}
    out = PAGE
    for k, v in rep.items():
        out = out.replace(k, v)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default=os.environ.get("GITHUB_USER", "christwellman"))
    ap.add_argument("--input", help="starred.json export (skips the star API call)")
    ap.add_argument("--contributed", help="JSON list of owner/repo to treat as contributed (skips search)")
    ap.add_argument("--orgs", help="comma-separated orgs to exclude (skips the orgs API call)")
    ap.add_argument("--out", default="docs/index.html")
    ap.add_argument("--history", default="history.json", help="star snapshots used for the stars-gained column")
    a = ap.parse_args()
    now = dt.datetime.now(dt.timezone.utc)
    stars = load_stars(a.user, a.input)
    orgs = {o.strip().lower() for o in a.orgs.split(",")} if a.orgs is not None else \
        {o["login"].lower() for o in paged(f"/users/{a.user}/orgs")}
    contributed = {x.lower() for x in json.load(open(a.contributed))} if a.contributed else contributed_repos(a.user)
    rows, dropped = rank(stars, a.user, orgs, contributed, now)
    hours = add_growth(rows, a.history, now)
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w") as f:
        f.write(render(rows, dropped, now, hours))
    with open(os.path.join(os.path.dirname(a.out) or ".", "index.json"), "w") as f:
        json.dump(rows, f, indent=1)
    print(f"{len(stars)} starred, {len(rows)} kept, dropped {dropped}")
    for x in rows[:5]:
        print(f"  #{x['rank']} {x['name']}  {x['stars']} stars  score {x['score']}")


if __name__ == "__main__":
    main()
