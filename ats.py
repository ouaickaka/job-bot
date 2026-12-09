#!/usr/bin/env python3
"""job-bot: ATS match + truthful tailoring for screened jobs.

For each screened shortlist job:
  1. Extract the advert's required / nice-to-have skills and the role title (OpenRouter /alpha/extractions, Clairic).
  2. Score the base CV against them (exact + synonym matching), like Resume-Matcher's keyword score.
  3. Find terms the advert wants that are TRUE for Kaka (in the evidence allow-list) but missing from the CV wording.
  4. Fact-check every term we would add with Jev (noul: "supported by the evidence?", must be >= 0.9).
  5. Build a tailored CV (headline, profile opening, skills order only; experience bullets never change) and render PDF.
  6. Store ats_score / ats_score_tailored / tailored_cv in jobs.db and write data/ats.md.

Run: uv run --with requests --with truststore --with pyyaml --with beautifulsoup4 python ats.py [--limit N]
"""
import json, re, sqlite3, subprocess, sys, shutil
from pathlib import Path
import truststore; truststore.inject_into_ssl()
import requests

ROOT = Path(__file__).parent; DATA = ROOT / "data"; OUT = DATA / "cvs"; OUT.mkdir(parents=True, exist_ok=True)
KEY = (Path.home() / ".config/job-bot/openrouter").read_text().strip()
BASE_MD = Path.home() / "Documents/Finances/Kaka_Patel_CV_2026_2page.md"
CSS = ROOT / "cv.css"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
H = {"Authorization": f"Bearer {KEY}"}

# Terms that are TRUE for Kaka (from cv-history/evidence.md and answers.md), each with the synonyms an advert may use.
TRUE_TERMS = {
    "Python": ["python"], "TypeScript": ["typescript", "ts"], "JavaScript": ["javascript", "js"], "React": ["react", "react.js", "reactjs"],
    "Node.js": ["node", "node.js", "nodejs"], "FastAPI": ["fastapi"], "SQL": ["sql"], "PostgreSQL": ["postgres", "postgresql"], "MongoDB": ["mongodb", "mongo"],
    "Cloudflare Workers": ["cloudflare", "cloudflare workers", "serverless", "edge"], "Terraform": ["terraform", "infrastructure as code", "iac"],
    "Docker": ["docker", "containers", "containerisation", "containerization"], "AWS": ["aws", "amazon web services", "lambda", "ses", "s3"],
    "GitLab CI/CD": ["ci/cd", "ci", "cicd", "gitlab", "continuous integration", "devops pipelines"], "Playwright": ["playwright", "end-to-end testing", "e2e"],
    "REST APIs": ["rest", "api", "apis", "rest api", "api integration"],
    "Large language models (LLMs)": ["llm", "llms", "large language model", "large language models", "genai", "gen ai", "generative ai"],
    "AI agents": ["agent", "agents", "ai agents", "agentic", "agentic ai", "multi-agent", "autonomous agents"],
    "Agentic workflows": ["agentic workflows", "workflow automation", "ai workflows", "orchestration"],
    "Prompt engineering": ["prompt engineering", "prompting", "prompt design"],
    "Claude / Anthropic API": ["claude", "anthropic"], "OpenAI API": ["openai", "gpt", "chatgpt"],
    "Model Context Protocol (MCP)": ["mcp", "model context protocol", "tool use", "function calling", "tool calling"],
    "RAG / retrieval": ["rag", "retrieval", "retrieval-augmented generation", "retrieval augmented generation", "semantic search", "knowledge base"],
    "LLM evaluation": ["evals", "evaluation", "llm evaluation", "ai evaluation", "testing llm", "benchmarks"],
    "AI-assisted development (Claude Code)": ["claude code", "ai coding", "ai-assisted development", "cursor", "copilot", "coding agents"],
    "AI strategy": ["ai strategy", "ai roadmap", "ai adoption", "ai transformation"], "AI governance": ["ai governance", "responsible ai", "ai risk", "guardrails"],
    "Data pipelines / ETL": ["etl", "elt", "data pipelines", "data pipeline", "data engineering", "medallion", "lakehouse", "data ingestion"],
    "Process automation": ["automation", "process automation", "intelligent automation", "rpa"],
    "Digital transformation": ["digital transformation", "transformation", "change programmes"],
    "Production deployment": ["production", "deployment", "shipping to production", "productionising", "productionizing"],
    "Line management": ["line management", "people management", "managing engineers", "team lead", "team leadership", "mentoring", "coaching"],
    "Hiring": ["hiring", "recruitment", "interviewing"], "Stakeholder management": ["stakeholder", "stakeholders", "stakeholder management", "client-facing", "customer-facing"],
    "Engineering standards / code review": ["code review", "engineering standards", "best practices", "change control"],
    "Vendor and cost management": ["vendor management", "cost optimisation", "cost optimization", "budget"],
    "CRM": ["crm", "customer relationship management"], "Design systems": ["design system", "design systems", "component library"],
    "Klaviyo": ["klaviyo"], "Zammad": ["zammad"], "Figma": ["figma"], "Microsoft Entra ID / SSO": ["entra", "azure ad", "sso", "single sign-on"],
    "Microsoft Clarity": ["microsoft clarity"], "Monitoring and observability": ["monitoring", "observability", "alerting", "uptime"], "Regulated environments (FCA/SRA)": ["regulated", "fca", "compliance", "financial services", "fintech"],
}
# Never claim these (known gaps) — used only for reporting
KNOWN_GAPS = ["azure", "kubernetes", "pytorch", "tensorflow", "fine-tuning", "fine tuning", "mlops", "spark", "databricks", "snowflake", "java", "scala",
              "golang", "rust", "c#", ".net", "phd", "security clearance", "computer vision", "model training", "gcp", "vertex"]
TITLE_FAMILIES = {  # truthful headline options keyed by what the advert is hiring for
    "forward deployed": "Forward Deployed AI Engineer | Head of the AI Team",
    "solutions": "AI Solutions Engineer | Head of the AI Team",
    "architect": "AI Solutions Architect | Head of the AI Team",
    "head of": "Head of AI and Digital Transformation | AI Engineer",
    "director": "Head of AI and Digital Transformation | AI Engineer",
    "manager": "AI Engineering Lead and Manager | Head of the AI Team",
    "lead": "Lead AI Engineer | Head of the AI Team",
    "staff": "Lead AI Engineer | Head of the AI Team",
    "principal": "Lead AI Engineer | Head of the AI Team",
    "automation": "AI and Automation Lead | Head of the AI Team",
    "strategist": "AI Strategy and Transformation Lead | Head of the AI Team",
    "engineer": "Senior AI Engineer | Head of the AI Team",
}
EVIDENCE = (Path(__file__).parent / "screen.py").read_text().split('PROFILE = """')[1].split('"""')[0] + """
Built: LLM assistants and agents in production; MCP connectors giving Claude/ChatGPT read-only access to company data (retrieval over CRM, emails, tickets);
business-wide email search; Medallion email/document data pipeline (Python, PostgreSQL, S3, Docker); AI code reviewer (TypeScript, Cloudflare Workers, Claude API);
self-serve app platform (Cloudflare Workers, React, MCP, Entra ID SSO); validated a claim-decision rules engine against live cases; measured AI over-flagging
(LLM output evaluation); customer sign-up journeys (React, TypeScript, Node.js, identity checks); CRM build; Terraform infrastructure; GitLab CI; Playwright tests;
AWS SES and Lambda; Klaviyo, Zammad, Figma, Microsoft Clarity; line-manages 4, hiring, engineering standards, vendor and cost control, regulated FCA/SRA business."""


def norm(t): return re.sub(r"[^a-z0-9+#./ -]", " ", t.lower()).strip()


EXTRA_VOCAB = ["kubernetes", "azure", "azure openai", "gcp", "google cloud", "vertex ai", "pytorch", "tensorflow", "jax", "hugging face", "fine-tuning",
               "lora", "mlops", "model serving", "vllm", "spark", "databricks", "snowflake", "airflow", "dbt", "kafka", "java", "scala",
               "golang", "rust", "c#", ".net", "ruby", "php", "kotlin", "swift", "graphql", "microservices", "distributed systems", "langchain", "langgraph",
               "llamaindex", "vector database", "pinecone", "weaviate", "pgvector", "elasticsearch", "redis", "next.js", "vue", "angular",
               "machine learning", "deep learning", "nlp", "computer vision", "data science", "statistics", "phd", "security clearance",
               "sc clearance", "power bi", "tableau", "salesforce", "sap", "servicenow", "uipath", "power automate", "copilot studio", "n8n",
               "make.com", "zapier", "git", "linux", "bash", "observability", "monitoring", "security", "gdpr", "iso 27001", "agile", "scrum",
               "product management", "pre-sales", "consulting", "technical leadership", "architecture", "system design", "testing", "tdd"]
VOCAB = sorted({norm(s) for syns in TRUE_TERMS.values() for s in syns} | {norm(c) for c in TRUE_TERMS} | {norm(v) for v in EXTRA_VOCAB}, key=len, reverse=True)
NICE_MARK = re.compile(r"(nice to have|desirable|bonus|plus|preferred|advantageous|ideally)", re.I)


def extract(advert):
    """Dictionary keyword extraction (Resume-Matcher style). Terms after a 'nice to have' marker count as nice."""
    a = norm(advert)
    cut = NICE_MARK.search(advert)
    nice_zone = norm(advert[cut.start():]) if cut else ""
    req_zone = norm(advert[:cut.start()]) if cut else a
    found_req, found_nice, taken = [], [], set()
    for v in VOCAB:
        if len(v) < 2: continue
        pat = r"(?<![a-z0-9])" + re.escape(v) + r"(?![a-z0-9])"
        canon = to_canon(v) or v
        if canon in taken: continue
        if re.search(pat, req_zone): found_req.append(v); taken.add(canon)
        elif nice_zone and re.search(pat, nice_zone): found_nice.append(v); taken.add(canon)
    return found_req, found_nice, "", 0.0


def term_present(term_phrase, text):
    p = norm(term_phrase)
    if not p: return False
    if re.search(r"(?<![a-z0-9])" + re.escape(p) + r"(?![a-z0-9])", text): return True
    for canon, syns in TRUE_TERMS.items():  # synonym match: advert phrase -> canon -> any synonym in CV
        if p in [norm(s) for s in syns] or norm(canon) == p:
            return any(re.search(r"(?<![a-z0-9])" + re.escape(norm(s)) + r"(?![a-z0-9])", text) for s in syns + [canon])
    return False


def to_canon(term_phrase):
    p = norm(term_phrase)
    for canon, syns in TRUE_TERMS.items():
        if p == norm(canon) or any(re.search(r"(?<![a-z0-9])" + re.escape(norm(s)) + r"(?![a-z0-9])", p) for s in syns):
            return canon
    return None


def score(req, nice, cv_text):
    t = norm(cv_text)
    rh = [x for x in req if term_present(x, t)]; nh = [x for x in nice if term_present(x, t)]
    total = 2 * len(req) + len(nice)
    return (round(100 * (2 * len(rh) + len(nh)) / total) if total else 0), rh, nh


def jev_supported(terms):
    if not terms: return {}
    qs = {f"t{i}": {"type": "noul", "instructions": f"Is the claim that Kaka has hands-on experience with '{t}' supported by his evidence?",
                    "criteria": {"true": "Clearly supported by the evidence", "false": "Not supported, or only loosely related"}} for i, t in enumerate(terms)}
    r = requests.post("https://openrouter.ai/api/alpha/decisions", headers=H, timeout=90,
                      json={"model": "typesafe/jev-1.13", "provider": {"data_collection": "deny", "zdr": True}, "questions": qs, "state": {"evidence": EVIDENCE}})
    r.raise_for_status(); a = r.json()["answers"]
    return {t: a[f"t{i}"]["noul"] for i, t in enumerate(terms)}


def tailor(base, role_title, add_terms, wanted_order):
    md = base
    fam = next((v for k, v in TITLE_FAMILIES.items() if k in role_title.lower()), None)
    if fam: md = re.sub(r"^\*\*Head of AI and Digital Transformation \| AI Engineer\*\*$", f"**{fam}**", md, count=1, flags=re.M)
    # Skills: put the advert's wanted (true) terms first in a "Core match" line; experience text untouched
    core = [t for t in add_terms] + [t for t in wanted_order if t and t not in add_terms]
    if core:
        line = "**Core skills for this role:** " + ", ".join(dict.fromkeys(core)) + "  \n"
        md = md.replace("## Skills\n\n", "## Skills\n\n" + line, 1)
    return md, fam


def pages(pdf):
    out = subprocess.run(["mdls", "-raw", "-name", "kMDItemNumberOfPages", str(pdf)], capture_output=True, text=True).stdout.strip()
    if out.isdigit(): return int(out)
    data = pdf.read_bytes(); return len(re.findall(rb"/Type\s*/Page[^s]", data))


def render(md, out_pdf):
    tmp = OUT / (out_pdf.stem + ".md"); tmp.write_text(md)
    html = OUT / (out_pdf.stem + ".html")
    subprocess.run(["pandoc", str(tmp), "-f", "markdown", "-t", "html5", "-s", "--css", str(CSS), "--metadata", "pagetitle=Kaka Patel CV",
                    "-o", str(html), "--embed-resources"], check=True, capture_output=True)
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={out_pdf}", f"file://{html}"],
                   check=True, capture_output=True)
    html.unlink(missing_ok=True)


def main():
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 1000
    if not CSS.exists(): sys.exit("missing cv.css")
    base = BASE_MD.read_text()
    db = sqlite3.connect(DATA / "jobs.db"); db.row_factory = sqlite3.Row
    for col in ["ats_required text", "ats_score int", "ats_score_tailored int", "ats_missing_true text", "ats_gaps text", "tailored_cv text", "ats_at text"]:
        try: db.execute(f"alter table jobs add column {col}")
        except sqlite3.OperationalError: pass
    rows = db.execute("""select * from jobs where status='shortlist' and screened_at is not null and ats_at is null
                         and length(coalesce(description,''))>300 order by final_score desc limit ?""", (limit,)).fetchall()
    cost = 0.0
    for i, r in enumerate(rows, 1):
        try:
            req, nice, role, c = extract(r["description"]); cost += c
        except Exception as e:
            print("extract failed:", r["title"], str(e)[:100]); continue
        if not req and not nice: continue
        s0, rh, nh = score(req, nice, base)
        missing = [x for x in req + nice if x not in rh + nh]
        gaps = [x for x in missing if any(g in norm(x) for g in KNOWN_GAPS)]
        candidates = list(dict.fromkeys(c for c in (to_canon(x) for x in missing if x not in gaps) if c))
        try:
            sup = jev_supported(candidates); cost += 0.00002
        except Exception as e:
            print("jev failed:", str(e)[:100]); sup = {}
        add = [t for t in candidates if sup.get(t, 0) >= 0.9]
        wanted = list(dict.fromkeys(c for c in (to_canon(x) for x in rh + nh) if c))
        md, fam = tailor(base, role or r["title"], add, wanted)
        s1, _, _ = score(req, nice, md)
        slug = re.sub(r"[^A-Za-z0-9]+", "_", f"{r['company']}_{r['title']}")[:70].strip("_")
        pdf = OUT / f"Kaka_Patel_CV_{slug}.pdf"
        try:
            render(md, pdf)
            if pages(pdf) > 2:  # keep it to two pages: drop least relevant skills line, then shorten core line
                md = re.sub(r"^\*\*Data and marketing technology:\*\*.*\n?", "", md, flags=re.M); render(md, pdf)
            if pages(pdf) > 2:
                md = re.sub(r"(\*\*Core skills for this role:\*\* )([^\n]*)", lambda m: m.group(1) + ", ".join(m.group(2).strip().split(", ")[:8]) + "  ", md); render(md, pdf)
            if pages(pdf) > 2: print("  still >2 pages:", pdf.name)
        except Exception as e: print("render failed:", e); pdf = None
        db.execute("""update jobs set ats_required=?, ats_score=?, ats_score_tailored=?, ats_missing_true=?, ats_gaps=?, tailored_cv=?, ats_at=datetime('now')
                      where source=? and ext_id=?""", (json.dumps({"required": req, "nice": nice}), s0, s1, json.dumps(add), json.dumps(gaps),
                                                       str(pdf) if pdf else None, r["source"], r["ext_id"]))
        db.commit()
        print(f"{i}/{len(rows)} {s0:>3}% -> {s1:>3}%  {r['title'][:55]} | {r['company']}  +{len(add)} true terms, {len(gaps)} gaps")
    print(f"done, cost ${cost:.4f}")
    # report
    rows = db.execute("select * from jobs where ats_at is not null and status='shortlist' order by ats_score_tailored desc, final_score desc").fetchall()
    L = [f"# ATS match — {len(rows)} roles", "", "Base = your current CV. Tailored = headline + skills order only (experience never changed). Apply automatically only at >= 70%.", "",
         "| Tailored | Base | Role | Company | Added (true) | Real gaps | CV |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['ats_score_tailored']}% | {r['ats_score']}% | [{r['title']}]({r['url']}) | {r['company']} | {', '.join(json.loads(r['ats_missing_true'] or '[]'))} | "
                 f"{', '.join(json.loads(r['ats_gaps'] or '[]'))} | {Path(r['tailored_cv']).name if r['tailored_cv'] else ''} |")
    (DATA / "ats.md").write_text("\n".join(L) + "\n")
    print("wrote data/ats.md")


if __name__ == "__main__":
    main()
