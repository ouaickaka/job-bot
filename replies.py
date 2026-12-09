#!/usr/bin/env python3
"""job-bot: read-only iCloud mail monitor for job replies.

Connects to imap.mail.me.com read-only, looks at recent mail, keeps only job-related messages
(from companies/recruiters you applied to, LinkedIn job mail, ATS senders, or job keywords),
classifies them with Jev (zero data retention) and extracts salary / interview details.
Nothing is moved, deleted or marked read. Non-job mail is never sent anywhere.

Run: uv run --with requests --with truststore python replies.py [--days N] [--dry]
"""
import email, imaplib, json, re, sqlite3, sys, datetime as dt
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
import truststore; truststore.inject_into_ssl()
import requests

ROOT = Path(__file__).parent; DATA = ROOT / "data"
CFG = Path.home() / ".config/job-bot"
USER = "ouaickaka@icloud.com"
PASSWORD = (CFG / "icloud").read_text().strip()
KEY = (CFG / "openrouter").read_text().strip()
DAYS = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 14
DRY = "--dry" in sys.argv

ATS_SENDERS = ["greenhouse", "lever.co", "ashbyhq", "workable", "smartrecruiters", "teamtailor", "recruitee", "workday", "icims", "bamboohr",
               "linkedin.com", "reed.co.uk", "adzuna", "jooble", "indeed", "hays", "harnham", "oliverbernard", "dgh", "bigred", "socium"]
JOB_WORDS = re.compile(r"\b(your application|application (for|to|received|update)|applied|your cv|interview|recruiter|recruitment|vacancy|"
                       r"candidate|hiring|job offer|offer of employment|assessment|shortlist|unsuccessful|regret to|next steps|"
                       r"thank you for applying|salary|notice period|the role|this role|opportunity)\b", re.I)
SKIP_SENDERS = re.compile(r"(jobs-noreply@linkedin|security-noreply@linkedin|messages-noreply@linkedin|jobalerts|job-alerts|newsletter|digest|"
                          r"marketing|promo|no-?reply@(adzuna|jooble)|uber|deliveroo|amazon|apple\.com|paypal|bank)", re.I)


def dec(v):
    try: return str(make_header(decode_header(v or "")))
    except Exception: return v or ""


def body_text(msg):
    parts = msg.walk() if msg.is_multipart() else [msg]
    text = ""
    for p in parts:
        ct = p.get_content_type()
        if ct in ("text/plain", "text/html") and "attachment" not in str(p.get("Content-Disposition", "")):
            try: t = p.get_payload(decode=True).decode(p.get_content_charset() or "utf-8", "replace")
            except Exception: continue
            if ct == "text/html": t = re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", t))
            text += "\n" + t
            if ct == "text/plain": break
    return re.sub(r"\s+", " ", text).strip()[:5000]


def applied_targets(db):
    rows = db.execute("select lower(company), title from jobs where status like 'applied%'").fetchall()
    names = {re.sub(r"[^a-z0-9 ]", "", c).strip() for c, _ in rows if c}
    try:  # also the manual log (companies applied to by hand)
        log = (Path.home() / "Documents/Finances/Job_applications_2026.md").read_text().lower()
        names |= {re.sub(r"[^a-z0-9 ]", "", m).strip() for m in re.findall(r"\|\s*\S[^|]*\|\s*([^|]+?)\s*\|", log)}
    except FileNotFoundError: pass
    return {n for n in names if len(n) > 2 and n not in {"company", "date"}}


def is_job_mail(frm, subject, text, targets):
    addr = frm.lower()
    if SKIP_SENDERS.search(addr): return False  # job alert digests: discovery already covers these
    hay = (addr + " " + subject + " " + text[:1500]).lower()
    if any(s in addr for s in ATS_SENDERS): return True
    if any(t in hay for t in targets): return bool(JOB_WORDS.search(subject + " " + text[:1500]))
    return bool(JOB_WORDS.search(subject)) and bool(JOB_WORDS.search(text[:1500]))


def classify(subject, frm, text):
    q = {
        "kind": {"type": "choice", "instructions": "What is this email about Kaka's job search?",
                 "criteria": {"received": "Automatic confirmation that an application was received",
                              "recruiter_interest": "A recruiter or company wants to talk, asks for a call, or asks for details",
                              "interview": "An interview, call or meeting is being arranged or confirmed",
                              "assessment": "A test, task or assessment to complete",
                              "rejection": "The application was unsuccessful or the role is closed",
                              "offer": "A job offer or offer discussion",
                              "not_job": "Not about Kaka's own job applications (marketing, alerts, newsletters, unrelated)"}},
        "needs_reply": {"type": "noul", "instructions": "Does this email need Kaka to reply or take action?",
                        "criteria": {"true": "Asks a question, requests availability, documents or a reply", "false": "Informational only"}},
    }
    r = requests.post("https://openrouter.ai/api/alpha/decisions", timeout=60, headers={"Authorization": f"Bearer {KEY}"},
                      json={"model": "typesafe/jev-1.13", "provider": {"data_collection": "deny", "zdr": True}, "questions": q,
                            "state": {"from": frm, "subject": subject, "email": text[:4000]}})
    r.raise_for_status(); a = r.json()["answers"]
    return a["kind"]["choice"], a["kind"]["confidence"], a["needs_reply"]["noul"]


def extract(text):
    body = {"model": "cloudflare/clairic", "provider": {"data_collection": "deny"},
            "fields": {"company": {"type": "text", "instructions": "The hiring company or recruitment agency"},
                       "role": {"type": "text", "instructions": "The job title being discussed"},
                       "salary": {"type": "text", "instructions": "Any salary, day rate or pay range mentioned, exactly as written"},
                       "when": {"type": "text", "instructions": "Any proposed or confirmed interview/call date and time, exactly as written"}},
            "state": text[:5000]}
    try:
        r = requests.post("https://openrouter.ai/api/alpha/extractions", json=body, timeout=60, headers={"Authorization": f"Bearer {KEY}"})
        r.raise_for_status(); a = r.json()["answers"]
        return {k: (a.get(k) or {}).get("value") for k in ("company", "role", "salary", "when")}
    except Exception:
        return {}


def main():
    db = sqlite3.connect(DATA / "jobs.db")
    db.execute("""create table if not exists replies(msg_id text primary key, received text, sender text, subject text, kind text,
                  confidence real, needs_reply real, company text, role text, salary text, interview_when text, seen_at text)""")
    targets = applied_targets(db)
    M = imaplib.IMAP4_SSL("imap.mail.me.com", 993)
    M.login(USER, PASSWORD)
    M.select("INBOX", readonly=True)  # read-only: nothing is marked read, moved or deleted
    since = (dt.date.today() - dt.timedelta(days=DAYS)).strftime("%d-%b-%Y")
    typ, ids = M.search(None, "SINCE", since)
    ids = ids[0].split()
    total, job, new = len(ids), 0, []
    for i in ids:
        typ, d = M.fetch(i, "(BODY.PEEK[])")
        msg = email.message_from_bytes(d[0][1])
        mid = msg.get("Message-ID") or f"{msg.get('Date')}|{msg.get('From')}"
        if db.execute("select 1 from replies where msg_id=?", (mid,)).fetchone(): continue
        frm, subject = dec(msg.get("From")), dec(msg.get("Subject"))
        text = body_text(msg)
        if not is_job_mail(frm, subject, text, targets): continue
        job += 1
        if DRY: new.append((frm, subject)); continue
        kind, conf, needs = classify(subject, frm, text)
        info = extract(text) if kind in ("recruiter_interest", "interview", "offer", "assessment") else {}
        try: when = parsedate_to_datetime(msg.get("Date")).isoformat()
        except Exception: when = msg.get("Date")
        db.execute("insert or ignore into replies values(?,?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                   (mid, when, parseaddr(frm)[1], subject, kind, conf, needs, info.get("company"), info.get("role"), info.get("salary"), info.get("when")))
        db.commit()
        new.append((kind, subject))
    M.logout()
    print(f"inbox: {total} emails in last {DAYS} days, {job} job-related")
    for n in new: print("  ", n[0], "|", n[1][:90])
    if not DRY:
        rows = db.execute("select received, kind, sender, subject, company, role, salary, interview_when, needs_reply from replies where kind!='not_job' order by received desc").fetchall()
        L = ["# Job replies", "", "| Date | Type | From | Subject | Company / role | Salary | Interview | Reply needed |", "|---|---|---|---|---|---|---|---|"]
        for r in rows:
            L.append(f"| {str(r[0])[:10]} | {r[1]} | {r[2]} | {r[3][:60]} | {r[4] or ''} {('/ ' + r[5]) if r[5] else ''} | {r[6] or ''} | {r[7] or ''} | {'YES' if (r[8] or 0) > 0.6 else ''} |")
        (DATA / "replies.md").write_text("\n".join(L) + "\n")
        print("wrote data/replies.md")


if __name__ == "__main__":
    main()
