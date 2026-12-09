#!/usr/bin/env python3
"""job-bot: discover and rank jobs from Adzuna, Greenhouse/Lever/Ashby boards and LinkedIn's public job search.

Run:  uv run --with requests --with truststore --with pyyaml --with beautifulsoup4 python discover.py
Output: data/jobs.db (all jobs seen, with status) and data/shortlist.md (ranked, new jobs that pass the filters).
Read-only: nothing here logs in anywhere or applies to anything.
"""
import json, re, sqlite3, time, html, datetime as dt
from pathlib import Path
from urllib.parse import quote

import truststore; truststore.inject_into_ssl()
import requests, yaml
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
DATA = ROOT / "data"; DATA.mkdir(exist_ok=True)
CFG = yaml.safe_load(open(ROOT / "config.yaml"))
SECRETS = Path.home() / ".config" / "job-bot"
S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"
NOW = dt.datetime.now(dt.timezone.utc)
SEARCH = CFG["search"]


def log(*a): print(*a, flush=True)


# ---------- sources ----------

def adzuna():
    f = SECRETS / "adzuna.json"
    if not f.exists():
        log("adzuna: skipped (add ~/.config/job-bot/adzuna.json with {\"app_id\":..,\"app_key\":..})"); return []
    k = json.load(open(f)); out = []
    for kw in SEARCH["keywords"]:
        r = S.get("https://api.adzuna.com/v1/api/jobs/gb/search/1", params={
            "app_id": k["app_id"], "app_key": k["app_key"], "results_per_page": 50, "what_phrase": kw,
            "max_days_old": SEARCH["max_age_days"], "content-type": "application/json"}, timeout=30)
        if not r.ok: log("adzuna", kw, r.status_code); continue
        for j in r.json().get("results", []):
            out.append(dict(source="adzuna", ext_id=str(j["id"]), title=j.get("title", ""), company=(j.get("company") or {}).get("display_name", ""),
                            location=(j.get("location") or {}).get("display_name", ""), url=j.get("redirect_url"),
                            salary_min=j.get("salary_min"), salary_max=j.get("salary_max"), posted=j.get("created"),
                            description=j.get("description", ""), apply_type="external"))
        time.sleep(0.5)
    log("adzuna:", len(out)); return out


def reed():
    f = SECRETS / "reed"
    if not f.exists():
        log("reed: skipped (no ~/.config/job-bot/reed)"); return []
    key = f.read_text().strip(); out = {}
    for kw in SEARCH["keywords"]:
        for params in ({"keywords": kw, "locationName": "Wolverhampton", "distanceFromLocation": 40},
                       {"keywords": kw + " remote"}):
            r = S.get("https://www.reed.co.uk/api/1.0/search", params={**params, "resultsToTake": 100, "minimumSalary": SEARCH["min_salary_gbp"], "graduate": "false"}, auth=(key, ""), timeout=30)
            if not r.ok: log("reed", kw, r.status_code); continue
            for j in r.json().get("results", []):
                try: posted = dt.datetime.strptime(j.get("date", ""), "%d/%m/%Y").replace(tzinfo=dt.timezone.utc)
                except ValueError: posted = None
                if posted and (NOW - posted).days > SEARCH["max_age_days"]: continue
                out[str(j["jobId"])] = dict(source="reed", ext_id=str(j["jobId"]), title=j.get("jobTitle", ""), company=j.get("employerName", ""),
                    location=j.get("locationName", "") + (" (Remote)" if "remote" in (j.get("jobTitle", "") + j.get("jobDescription", "")).lower() else ""),
                    url=j.get("jobUrl"), salary_min=j.get("minimumSalary"), salary_max=j.get("maximumSalary"),
                    posted=posted.isoformat() if posted else None, description=html.unescape(j.get("jobDescription", "")), apply_type="external")
            time.sleep(0.4)
    log("reed:", len(out)); return list(out.values())


def jooble():
    """Jooble REST API (search only; 100 requests/day on the free key, this uses ~22)."""
    f = SECRETS / "jooble"
    if not f.exists():
        log("jooble: skipped (no ~/.config/job-bot/jooble)"); return []
    key = f.read_text().strip(); out = {}
    since = (NOW - dt.timedelta(days=SEARCH["max_age_days"])).strftime("%Y-%m-%d")
    for kw in SEARCH["keywords"]:
        for loc, radius, extra in (("Wolverhampton, United Kingdom", "40", ""), ("United Kingdom", None, " remote")):
            body = {"keywords": kw + extra, "location": loc, "datecreatedfrom": since, "page": "1"}
            if radius: body["radius"] = radius
            r = S.post(f"https://jooble.org/api/{key}", json=body, timeout=30)
            if not r.ok: log("jooble", kw, r.status_code); continue
            for j in r.json().get("jobs", []):
                if re.search(r",\s*(AL|USA|US|United States)\b", j.get("location", "")): continue
                jid = str(j.get("id"))
                out[jid] = dict(source="jooble", ext_id=jid, title=html.unescape(j.get("title", "")), company=j.get("company", ""),
                                location=j.get("location", "") + (" (Remote)" if "remote" in (j.get("title", "") + j.get("snippet", "") + j.get("type", "")).lower() else ""),
                                url=j.get("link"), salary_text=j.get("salary", ""), posted=j.get("updated"),
                                description=html.unescape(re.sub("<[^>]+>", " ", j.get("snippet", ""))), apply_type="external")
            time.sleep(0.4)
    log("jooble:", len(out)); return list(out.values())


def ats_boards():
    cache_f = DATA / "ats_slugs.json"
    cache = json.load(open(cache_f)) if cache_f.exists() else {}
    out = []
    for slug in CFG["companies"]:
        kinds = [cache[slug]] if slug in cache else ["greenhouse", "lever", "ashby"]
        for kind in kinds:
            if kind is None: continue
            try:
                jobs = fetch_ats(kind, slug)
            except Exception as e:
                jobs = None
            if jobs is not None:
                cache[slug] = kind; out += jobs; break
        else:
            cache.setdefault(slug, None)
        time.sleep(0.2)
    json.dump(cache, open(cache_f, "w"), indent=1)
    log("ats boards:", len(out), "jobs from", sum(1 for v in cache.values() if v), "companies")
    return out


def fetch_ats(kind, slug):
    if kind == "greenhouse":
        r = S.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", params={"content": "true"}, timeout=20)
        if r.status_code != 200: return None
        return [dict(source="greenhouse", ext_id=f"{slug}:{j['id']}", title=j["title"], company=slug,
                     location=(j.get("location") or {}).get("name", ""), url=j.get("absolute_url"),
                     posted=j.get("updated_at"), description=html.unescape(re.sub("<[^>]+>", " ", html.unescape(j.get("content", ""))))[:4000],
                     apply_type="greenhouse") for j in r.json().get("jobs", [])]
    if kind == "lever":
        r = S.get(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"}, timeout=20)
        if r.status_code != 200 or not isinstance(r.json(), list): return None
        return [dict(source="lever", ext_id=f"{slug}:{j['id']}", title=j["text"], company=slug,
                     location=" / ".join(filter(None, [(j.get("categories") or {}).get("location"), j.get("workplaceType")])),
                     url=j.get("hostedUrl"), posted=dt.datetime.fromtimestamp(j.get("createdAt", 0) / 1000, dt.timezone.utc).isoformat(),
                     description=(j.get("descriptionPlain") or "")[:4000], apply_type="lever") for j in r.json()]
    if kind == "ashby":
        r = S.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", params={"includeCompensation": "true"}, timeout=20)
        if r.status_code != 200: return None
        out = []
        for j in r.json().get("jobs", []):
            comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
            out.append(dict(source="ashby", ext_id=f"{slug}:{j['id']}", title=j["title"], company=slug,
                            location=" / ".join(filter(None, [j.get("location"), "Remote" if j.get("isRemote") else ""])),
                            url=j.get("jobUrl"), posted=j.get("publishedAt"), salary_text=comp,
                            description=(j.get("descriptionPlain") or "")[:4000], apply_type="ashby"))
        return out


def linkedin_public():
    """LinkedIn's logged-out public job search (no account used)."""
    out, seen = [], set()
    secs = SEARCH["max_age_days"] * 86400
    for kw in SEARCH["keywords"]:
        for loc, extra in [("United Kingdom", "&f_WT=2"), ("West Midlands, England, United Kingdom", ""), ("Manchester, England, United Kingdom", "")]:
            for start in (0, 25):
                u = (f"https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords={quote(kw)}"
                     f"&location={quote(loc)}&f_TPR=r{secs}&f_AL=true{extra}&start={start}")
                r = S.get(u, timeout=20)
                if r.status_code == 429: log("linkedin: rate limited, pausing"); time.sleep(20); continue
                if r.status_code != 200 or not r.text.strip(): break
                soup = BeautifulSoup(r.text, "html.parser")
                cards = soup.select("div.base-card, li")
                n = 0
                for c in cards:
                    urn = c.get("data-entity-urn") or (c.select_one("[data-entity-urn]") or {}).get("data-entity-urn") if c else None
                    m = re.search(r"(\d{6,})", urn or "")
                    if not m: continue
                    jid = m.group(1)
                    if jid in seen: continue
                    seen.add(jid); n += 1
                    t = lambda sel: (c.select_one(sel).get_text(" ", strip=True) if c.select_one(sel) else "")
                    sal = t(".job-search-card__salary-info")
                    tm = c.select_one("time")
                    out.append(dict(source="linkedin", ext_id=jid, title=t(".base-search-card__title"), company=t(".base-search-card__subtitle"),
                                    location=t(".job-search-card__location") + (" (Remote)" if extra else ""), url=f"https://www.linkedin.com/jobs/view/{jid}/",
                                    posted=tm.get("datetime") if tm else None, salary_text=sal, description="", apply_type="linkedin_easy_apply"))
                if n == 0: break
                time.sleep(1.5)
    log("linkedin public:", len(out)); return out


# ---------- filtering & scoring ----------

def money(text):
    vals = []
    for m in re.finditer(r"£\s?(\d[\d,.]*)\s*([kK])?|(\d[\d,.]*)\s*([kK])\s*GBP|(\d[\d,.]*)\s*GBP", text or ""):
        num = m.group(1) or m.group(3) or m.group(5); k = m.group(2) or m.group(4)
        try: v = float(num.replace(",", ""))
        except ValueError: continue
        if k: v *= 1000
        if "/day" in (text or "") or "daily" in (text or "").lower(): v *= 220
        if 15000 < v < 1_000_000: vals.append(v)
    return (min(vals), max(vals)) if vals else (None, None)


def evaluate(j):
    title = j["title"].lower(); loc = (j.get("location") or "").lower()
    kws = [k.lower() for k in SEARCH["keywords"]]
    title_hit = any(k in title for k in kws) or re.search(r"\b(ai|llm|gen ?ai|agent|ml)\b", title)
    if not title_hit: return None, "title"
    if any(w in title for w in SEARCH["exclude_title_words"]): return None, "excluded title"
    remote = "remote" in loc
    hybrid = "hybrid" in loc
    local = any(x in loc for x in SEARCH["ok_locations"])
    uk = any(x in loc for x in ["uk", "united kingdom", "england", "scotland", "wales", "london", "manchester", "birmingham", "leeds", "bristol",
                                "cambridge", "oxford", "edinburgh", "glasgow", "reading", "milton keynes", "nottingham", "leicester"])
    if j["source"] in ("greenhouse", "lever", "ashby") and not (uk or (remote and any(x in loc for x in ["emea", "europe", "uk"]))):
        return None, "not UK"
    # happy to travel within reason, not relocating: remote, local, or UK hybrid only
    if not (remote or local or (SEARCH.get("allow_uk_hybrid") and hybrid and uk)):
        # Adzuna and company boards often give just a city ("London") with no remote/hybrid info:
        # keep UK ones for Jev to judge from the full advert instead of dropping them.
        if not (j["source"] in ("adzuna", "reed", "jooble", "greenhouse", "lever", "ashby") and (uk or j["source"] in ("adzuna", "reed", "jooble"))):
            return None, "location"
        j["needs_location_check"] = True
    lo, hi = (j.get("salary_min"), j.get("salary_max")) if j.get("salary_min") else money(j.get("salary_text") or j.get("description", "")[:600])
    if hi and hi < SEARCH["min_salary_gbp"]: return None, "salary"
    s = 50
    for w, pts in [("head of", 25), ("lead", 20), ("principal", 18), ("staff", 15), ("senior", 12), ("forward deployed", 15),
                   ("agentic", 15), ("architect", 10), ("solutions", 6), ("llm", 8), ("applied ai", 10), ("automation", 5)]:
        if w in title: s += pts
    if remote: s += 10
    if hybrid and not local and not remote: s -= 8   # travel needed
    if j.get("needs_location_check"): s -= 10        # unknown working pattern until Jev reads the advert
    if any(x in loc for x in ["birmingham", "wolverhampton", "west midlands", "solihull"]): s += 12
    if hi: s += min(25, (hi - 60000) / 4000)
    if j["apply_type"] in ("greenhouse", "lever", "ashby", "linkedin_easy_apply"): s += 5
    j["salary_lo"], j["salary_hi"] = lo, hi
    return round(s), "ok"


def rescore(db):
    rows = db.execute("select source,ext_id,title,company,location,url,salary_lo,salary_hi,salary_text,posted,apply_type,description from jobs").fetchall()
    keys = ["source","ext_id","title","company","location","url","salary_min","salary_max","salary_text","posted","apply_type","description"]
    return [dict(zip(keys, r)) for r in rows]


def main():
    db = sqlite3.connect(DATA / "jobs.db")
    db.execute("""create table if not exists jobs(source text, ext_id text, title text, company text, location text, url text,
        salary_lo real, salary_hi real, salary_text text, posted text, apply_type text, score int, status text,
        first_seen text, description text, primary key(source, ext_id))""")
    import sys
    if "--rescore" in sys.argv: jobs = rescore(db)
    elif "--only" in sys.argv:
        which = sys.argv[sys.argv.index("--only") + 1].split(",")
        jobs = sum([{"adzuna": adzuna, "reed": reed, "jooble": jooble, "ats": ats_boards, "linkedin": linkedin_public}[w]() for w in which], [])
    else: jobs = adzuna() + reed() + jooble() + ats_boards() + linkedin_public()
    new = 0; keep = []
    for j in jobs:
        score, why = evaluate(j)
        status = "shortlist" if score else f"filtered:{why}"
        cur = db.execute("select status from jobs where source=? and ext_id=?", (j["source"], j["ext_id"])).fetchone()
        if cur is not None:
            db.execute("update jobs set score=?, status=? where source=? and ext_id=? and status not like 'applied%' and screened_at is null", (score, status, j["source"], j["ext_id"]))
        if cur is None:
            new += 1
            db.execute("insert into jobs(source,ext_id,title,company,location,url,salary_lo,salary_hi,salary_text,posted,apply_type,score,status,first_seen,description) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (j["source"], j["ext_id"], j["title"], j["company"], j.get("location"),
                       j.get("url"), j.get("salary_lo"), j.get("salary_hi"), j.get("salary_text"), j.get("posted"), j["apply_type"], score,
                       status, NOW.isoformat(), j.get("description", "")[:4000]))
        if score and not db.execute("select 1 from jobs where source=? and ext_id=? and status like 'applied%'", (j["source"], j["ext_id"])).fetchone():
            keep.append((score, j))
    db.commit()
    # de-duplicate the same role seen on several sources (title+company)
    best = {}
    for s, j in keep:
        key = (re.sub(r"\W+", " ", j["title"].lower()).strip(), j["company"].lower().strip())
        if key not in best or s > best[key][0]: best[key] = (s, j)
    ranked = sorted(best.values(), key=lambda x: -x[0])
    lines = [f"# Shortlist — {NOW:%d %b %Y %H:%M}", "", f"{len(ranked)} roles pass the filters ({new} new rows this run).", "",
             "| Score | Role | Company | Location | Pay | Apply via |", "|---|---|---|---|---|---|"]
    for s, j in ranked[:150]:
        pay = j.get("salary_text") or (f"£{j['salary_lo']:,.0f}–£{j['salary_hi']:,.0f}" if j.get("salary_hi") else "")
        lines.append(f"| {s} | [{j['title']}]({j['url']}) | {j['company']} | {j.get('location','')} | {pay} | {j['apply_type']} |")
    (DATA / "shortlist.md").write_text("\n".join(lines) + "\n")
    log(f"shortlist: {len(ranked)} roles -> data/shortlist.md")


if __name__ == "__main__":
    main()
