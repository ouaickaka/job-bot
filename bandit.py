#!/usr/bin/env python3
"""job-bot: choose today's applications with Thompson sampling (explore / exploit).

Arms = role family x seniority x channel. Each arm keeps Beta(1 + successes, prior_b + failures) for "got a positive reply"
(recruiter interest, interview, assessment or offer). Every candidate job gets a draw from its arm's Beta; the highest draws
fill today's slots, so arms with little data get explored and arms that earn replies get more applications over time.
Thompson sampling has optimal (logarithmic) regret: Agrawal & Goyal 2012; Kaufmann, Korda & Munos 2012.

Hard rules are never explored: UK, no relocation, not junior, no red flags, truthful answers.
Run: python3 bandit.py [--date YYYY-MM-DD]   (no network; reads/writes data/jobs.db)
"""
import json, random, re, sqlite3, sys, datetime as dt
from pathlib import Path

ROOT = Path(__file__).parent; DATA = ROOT / "data"
DAILY_TOTAL = 5          # applications per day
LINKEDIN_CAP = 8         # hard ceiling for LinkedIn Easy Apply per day
PRIOR_B = 19             # Beta(1, 19): prior mean 5% positive-reply rate for cold applications
NO_REPLY_DAYS = 21       # no reply after this many days counts as a failure
POSITIVE = ("recruiter_interest", "interview", "assessment", "offer")

FAMILIES = [("forward deployed", "forward_deployed"), ("head of", "head_of"), ("director", "head_of"), ("vp", "head_of"),
            ("architect", "architect"), ("solutions", "solutions"), ("manager", "manager"), ("automation", "automation"),
            ("strateg", "strategy"), ("consult", "consulting"), ("lead", "lead_engineer"), ("staff", "lead_engineer"),
            ("principal", "lead_engineer"), ("engineer", "engineer"), ("developer", "engineer")]


def family(title):
    t = (title or "").lower()
    return next((f for k, f in FAMILIES if k in t), "other")


def channel(apply_type):
    return "linkedin" if apply_type == "linkedin_easy_apply" else ("company_ats" if apply_type in ("greenhouse", "lever", "ashby", "workable", "smartrecruiters") else "board")


def arm_of(r):
    return f"{family(r['title'])}|{r['jev_seniority'] or 'unknown'}|{channel(r['apply_type'])}"


def main():
    today = sys.argv[sys.argv.index("--date") + 1] if "--date" in sys.argv else dt.date.today().isoformat()
    db = sqlite3.connect(DATA / "jobs.db"); db.row_factory = sqlite3.Row
    db.execute("""create table if not exists applications(source text, ext_id text, arm text, pool text, theta real, planned_on text,
                  applied_on text, outcome text, outcome_on text, primary key(source, ext_id))""")

    # 1. outcomes: link replies to applications by company name, then score arms
    apps = db.execute("""select a.*, j.company from applications a join jobs j using(source, ext_id) where a.applied_on is not null""").fetchall()
    replies = db.execute("select received, kind, company, sender, subject from replies where kind != 'not_job'").fetchall() if \
        db.execute("select 1 from sqlite_master where name='replies'").fetchone() else []
    for a in apps:
        if a["outcome"]: continue
        comp = re.sub(r"[^a-z0-9]", "", (a["company"] or "").lower())
        hit = next((r for r in replies if comp and len(comp) > 3 and comp in re.sub(r"[^a-z0-9]", "", f"{r['company']} {r['sender']} {r['subject']}".lower())
                    and str(r["received"])[:10] >= a["applied_on"]), None)
        if hit and hit["kind"] in POSITIVE + ("rejection",):
            db.execute("update applications set outcome=?, outcome_on=? where source=? and ext_id=?",
                       ("success" if hit["kind"] in POSITIVE else "failure", str(hit["received"])[:10], a["source"], a["ext_id"]))
        elif (dt.date.fromisoformat(today) - dt.date.fromisoformat(a["applied_on"])).days > NO_REPLY_DAYS:
            db.execute("update applications set outcome='failure', outcome_on=? where source=? and ext_id=?", (today, a["source"], a["ext_id"]))
    db.commit()
    stats = {}
    for r in db.execute("select arm, outcome from applications where outcome is not null"):
        s, f = stats.get(r["arm"], (0, 0)); stats[r["arm"]] = (s + (r["outcome"] == "success"), f + (r["outcome"] == "failure"))

    # 2. candidate pools (hard rules applied in SQL; never explored)
    hard = "jev_location >= 0.35 and coalesce(jev_redflag,0) <= 0.7 and coalesce(jev_seniority,'') != 'junior'"
    done = "and not exists (select 1 from applications a where a.source=jobs.source and a.ext_id=jobs.ext_id) and status not like 'applied%'"
    exploit = db.execute(f"select *, 'best_match' pool from jobs where status='shortlist' and coalesce(ats_score_tailored,0) >= 70 and {hard} {done}").fetchall()
    explore = db.execute(f"""select *, 'pot_luck' pool from jobs where screened_at is not null and {hard} {done} and (
                               (status='filtered:jev_poor_fit' and jev_fit >= 0.5)
                            or (status='shortlist' and coalesce(ats_score_tailored,0) between 40 and 69)
                            or (status='shortlist' and ats_at is null))""").fetchall()

    # 3. Thompson draw per job from its arm's Beta posterior (pot-luck jobs share the same arms, so learning transfers)
    rnd = random.Random(f"{today}")
    scored = []
    for r in list(exploit) + list(explore):
        s, f = stats.get(arm_of(r), (0, 0))
        theta = rnd.betavariate(1 + s, PRIOR_B + f)
        if r["pool"] == "best_match": theta *= 1.0 + 0.002 * (r["final_score"] or 0)  # tiny tie-break toward stronger matches
        scored.append((theta, r))
    scored.sort(key=lambda x: -x[0])

    picked, li, seen = [], 0, set()
    for theta, r in scored:
        key = (re.sub(r"\W+", " ", r["title"].lower()).strip(), (r["company"] or "").lower())
        if key in seen: continue
        if channel(r["apply_type"]) == "linkedin" and li >= LINKEDIN_CAP: continue
        seen.add(key); picked.append((theta, r)); li += channel(r["apply_type"]) == "linkedin"
        if len(picked) >= DAILY_TOTAL: break
    for theta, r in picked:
        db.execute("insert or ignore into applications(source, ext_id, arm, pool, theta, planned_on) values(?,?,?,?,?,?)",
                   (r["source"], r["ext_id"], arm_of(r), r["pool"], round(theta, 4), today))
    db.commit()

    # 4. reports
    L = [f"# Today's applications — {today}", "", f"{len(picked)} picked by Thompson sampling from {len(exploit)} best matches and {len(explore)} pot-luck candidates.", "",
         "| Pool | Role | Company | Arm | Draw | ATS | Tailored CV |", "|---|---|---|---|---|---|---|"]
    for theta, r in picked:
        L.append(f"| {r['pool']} | [{r['title']}]({r['url']}) | {r['company']} | {arm_of(r)} | {theta:.3f} | {r['ats_score_tailored'] or '–'}% | "
                 f"{Path(r['tailored_cv']).name if r['tailored_cv'] else 'base CV'} |")
    (DATA / "today.md").write_text("\n".join(L) + "\n")
    arms = sorted({arm_of(r) for _, r in scored} | set(stats))
    L = ["# What the bandit has learned", "", "Positive = recruiter interest, interview, assessment or offer. Prior: 5% reply rate.", "",
         "| Arm (family / seniority / channel) | Applied with outcome | Positive | Posterior mean reply rate |", "|---|---|---|---|"]
    for a in sorted(arms, key=lambda a: -((stats.get(a, (0, 0))[0] + 1) / (sum(stats.get(a, (0, 0))) + 1 + PRIOR_B))):
        s, f = stats.get(a, (0, 0))
        L.append(f"| {a} | {s + f} | {s} | {(1 + s) / (1 + PRIOR_B + s + f):.1%} |")
    (DATA / "learning.md").write_text("\n".join(L) + "\n")
    pools = {p: sum(1 for _, r in picked if r["pool"] == p) for p in ("best_match", "pot_luck")}
    print(f"picked {len(picked)}: {pools} | candidates: {len(exploit)} best, {len(explore)} pot luck | arms with data: {len(stats)}")


if __name__ == "__main__":
    main()
