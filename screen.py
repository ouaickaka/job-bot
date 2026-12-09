#!/usr/bin/env python3
"""job-bot: Jev screening of shortlisted jobs (OpenRouter /alpha/decisions, zero data retention).

For each shortlisted job not yet screened: fetch the full advert (LinkedIn public page or stored description),
ask Jev typed questions, store the answers, and re-rank. Cost ~ $0.00002 per job.
Run: uv run --with requests --with truststore --with pyyaml --with beautifulsoup4 python screen.py [--limit N]
"""
import json, re, sqlite3, sys, time
from pathlib import Path
import truststore; truststore.inject_into_ssl()
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent; DATA = ROOT / "data"
KEY = (Path.home() / ".config/job-bot/openrouter").read_text().strip()
S = requests.Session(); S.headers["User-Agent"] = "Mozilla/5.0 (Macintosh) Chrome/131 Safari/537.36"

PROFILE = """Kaka Patel. Head of the AI Team (AI Process Implementation Manager) at a UK regulated consumer-claims group, Wolverhampton.
Self-taught, ~2 years building production AI: LLM assistants and agents, agentic workflows, Claude Code / AI-assisted engineering,
MCP connectors, data pipelines (medallion, Python, PostgreSQL), customer journeys and CRM (TypeScript, React), Cloudflare Workers,
Terraform, GitLab CI. Leads a team of 4, hiring, engineering standards, vendor and cost control, director reporting.
Not experienced in: ML model training/research, Azure, Kubernetes, Java/.NET. Degree in Accounting. UK right to work. Notice 6 months.
Lives in Wolverhampton; happy to travel within reason (hybrid), will not relocate."""

QUESTIONS = {
  "location_ok": {"type": "noul", "instructions": "Can Kaka do this job from Wolverhampton (West Midlands, UK) without relocating, given he is happy to commute or travel within reason for hybrid work?",
                  "criteria": {"true": "Fully remote in the UK, hybrid with occasional travel, or based within commuting distance of the West Midlands",
                               "false": "Requires relocation, frequent on-site presence far from the Midlands, or is outside the UK"}},
  "seniority": {"type": "choice", "instructions": "What seniority level is this role?",
                "criteria": {"junior": "Junior, graduate or entry level", "mid": "Mid-level engineer",
                             "senior": "Senior or lead individual contributor", "leadership": "Head of, director, principal or manager of a team"}},
  "fit": {"type": "score", "instructions": "How well does Kaka's experience match what this role actually requires?",
          "criteria": ["Poor fit: core requirements he lacks (e.g. ML research, a stack he hasn't used)",
                       "Partial fit: some overlap but notable gaps",
                       "Good fit: most requirements match his experience",
                       "Strong fit: closely matches his production AI, agentic and leadership experience"]},
  "red_flag": {"type": "noul", "instructions": "Does the advert contain a hard requirement Kaka clearly cannot meet (security clearance, a specific degree, visa-only, mandatory 5 days on-site far away, or a language other than English)?",
               "criteria": {"true": "Has a disqualifying hard requirement", "false": "No disqualifying hard requirement"}},
}


db_upd = []  # (url, apply_type, source, ext_id) collected while fetching adverts


def advert(row):
    source, ext_id, desc = row["source"], row["ext_id"], row["description"] or ""
    if source == "linkedin" and len(desc) < 200:
        r = S.get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{ext_id}", timeout=20)
        if r.status_code == 429: time.sleep(20); r = S.get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{ext_id}", timeout=20)
        if r.ok:
            soup = BeautifulSoup(r.text, "html.parser")
            d = soup.select_one(".show-more-less-html__markup, .description__text")
            crit = " | ".join(li.get_text(" ", strip=True) for li in soup.select(".description__job-criteria-item"))
            desc = ((d.get_text(" ", strip=True) if d else "") + "\n" + crit)[:6000]
        time.sleep(1.2)
    if source == "reed" and len(desc) < 1200:
        try:
            key = (Path.home() / ".config/job-bot/reed").read_text().strip()
            r = S.get(f"https://www.reed.co.uk/api/1.0/jobs/{ext_id}", auth=(key, ""), timeout=20)
            if r.ok:
                jd = r.json()
                d = BeautifulSoup(jd.get("jobDescription", ""), "html.parser").get_text(" ", strip=True)
                if len(d) > len(desc): desc = d[:6000]
                ext = jd.get("externalUrl") or ""
                kind = next((k for k in ("greenhouse", "lever", "ashby", "workable", "smartrecruiters") if k in ext), None)
                row_upd = (ext or jd.get("jobUrl"), kind or "reed", row["source"], ext_id)
                db_upd.append(row_upd)
        except Exception: pass
    if source == "adzuna" and len(desc) < 1200 and row["url"]:
        try:
            r = S.get(row["url"], timeout=20, allow_redirects=True)
            if r.ok:
                soup = BeautifulSoup(r.text, "html.parser")
                for t in soup(["script", "style", "nav", "header", "footer"]): t.decompose()
                body = soup.select_one("section.adp-body, .adp-body, main, article") or soup.body
                text = re.sub(r"\s+", " ", body.get_text(" ", strip=True)) if body else ""
                if len(text) > len(desc): desc = text[:6000]
        except Exception: pass
        time.sleep(0.8)
    return desc


def jev(state):
    r = requests.post("https://openrouter.ai/api/alpha/decisions", timeout=60,
                      headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
                      json={"model": "typesafe/jev-1.13", "provider": {"data_collection": "deny", "zdr": True},
                            "questions": QUESTIONS, "state": state})
    r.raise_for_status(); j = r.json()
    return j["answers"], j.get("usage", {}).get("cost", 0)


def main():
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 400
    db = sqlite3.connect(DATA / "jobs.db"); db.row_factory = sqlite3.Row
    for col in ["jev_location real", "jev_seniority text", "jev_fit real", "jev_redflag real", "final_score real", "screened_at text"]:
        try: db.execute(f"alter table jobs add column {col}")
        except sqlite3.OperationalError: pass
    rows = db.execute("select * from jobs where status='shortlist' and screened_at is null order by score desc limit ?", (limit,)).fetchall()
    total = 0.0
    for i, row in enumerate(rows, 1):
        desc = advert(row)
        while db_upd:
            u = db_upd.pop(); db.execute("update jobs set url=?, apply_type=? where source=? and ext_id=?", u)
        if desc and desc != (row["description"] or ""):
            db.execute("update jobs set description=? where source=? and ext_id=?", (desc, row["source"], row["ext_id"]))
        try:
            a, cost = jev({"candidate": PROFILE, "job_title": row["title"], "company": row["company"],
                           "location": row["location"] or "", "salary": row["salary_text"] or "", "advert": desc[:5000]})
        except Exception as e:
            print("jev error", row["title"], str(e)[:120]); continue
        total += cost
        loc, red = a["location_ok"]["noul"], a["red_flag"]["noul"]
        sen, fit = a["seniority"]["choice"], a["fit"]["score"]  # fit 0..3
        final = row["score"] + (fit - 1.5) * 20 + (loc - 0.5) * 30 - red * 40 + {"junior": -60, "mid": -10, "senior": 5, "leadership": 10}[sen]
        status = "shortlist"
        if loc < 0.35: status = "filtered:jev_location"
        elif red > 0.7: status = "filtered:jev_redflag"
        elif sen == "junior": status = "filtered:jev_junior"
        elif fit < 0.9: status = "filtered:jev_poor_fit"
        db.execute("""update jobs set jev_location=?, jev_seniority=?, jev_fit=?, jev_redflag=?, final_score=?, status=?, screened_at=datetime('now')
                      where source=? and ext_id=?""", (loc, sen, fit, red, round(final), status, row["source"], row["ext_id"]))
        db.commit()
        if i % 20 == 0: print(f"{i}/{len(rows)} screened, ${total:.4f}")
    print(f"screened {len(rows)} jobs, Jev cost ${total:.4f}")
    # write ranked shortlist
    rows = db.execute("""select * from jobs where status='shortlist' and screened_at is not null order by final_score desc""").fetchall()
    lines = [f"# Screened shortlist — {len(rows)} roles", "", "Location = can do it from Wolverhampton without relocating (0–1). Fit = 0–3.", "",
             "| Score | Role | Company | Location | Pay | Seniority | Fit | Loc | Apply via |", "|---|---|---|---|---|---|---|---|---|"]
    seen = set()
    for r in rows:
        k = (re.sub(r"\W+", " ", r["title"].lower()).strip(), (r["company"] or "").lower())
        if k in seen: continue
        seen.add(k)
        lines.append(f"| {r['final_score']:.0f} | [{r['title']}]({r['url']}) | {r['company']} | {r['location']} | {r['salary_text'] or ''} | {r['jev_seniority']} | {r['jev_fit']:.1f} | {r['jev_location']:.2f} | {r['apply_type']} |")
    (DATA / "screened.md").write_text("\n".join(lines) + "\n")
    print("wrote data/screened.md:", len(seen), "roles")


if __name__ == "__main__":
    main()
