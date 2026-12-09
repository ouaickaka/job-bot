"""Engine: ATS keyword matching and truthful CV tailoring. Pure: no I/O.

Only headline and skills order ever change. Experience text is never touched. A term is added to the CV only when the
Jev fact-check says the evidence supports it (threshold below). Vocabulary and synonyms are policy and live here.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache

from jobbot.contracts import StoredJob
from jobbot.utilities import config

FACT_CHECK_THRESHOLD = 0.9
TAILOR_HEADLINE = re.compile(r"^\*\*Head of AI and Digital Transformation \| AI Engineer\*\*$", re.M)
SKILLS_HEADING = "## Skills\n\n"
CORE_LINE_PREFIX = "**Core skills for this role:** "
DATA_LINE = re.compile(r"^\*\*Data and marketing technology:\*\*.*\n?", re.M)
CORE_LINE = re.compile(r"(\*\*Core skills for this role:\*\* )([^\n]*)")
CORE_LINE_ITEMS = 8
NICE_MARK = re.compile(r"(nice to have|desirable|bonus|plus|preferred|advantageous|ideally)", re.I)

# Terms that are TRUE for Kaka, each with the synonyms an advert may use.
TRUE_TERMS: dict[str, list[str]] = {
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
}  # fmt: skip

# Known gaps: never claimed; used only for reporting.
KNOWN_GAPS = [
    "azure", "kubernetes", "pytorch", "tensorflow", "fine-tuning", "fine tuning", "mlops", "spark", "databricks", "snowflake", "java", "scala",
    "golang", "rust", "c#", ".net", "phd", "security clearance", "computer vision", "model training", "gcp", "vertex",
]  # fmt: skip

# Headline options keyed by what the advert is hiring for (first match wins).
TITLE_FAMILIES = {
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

EXTRA_VOCAB = [
    "kubernetes", "azure", "azure openai", "gcp", "google cloud", "vertex ai", "pytorch", "tensorflow", "jax", "hugging face", "fine-tuning",
    "lora", "mlops", "model serving", "vllm", "spark", "databricks", "snowflake", "airflow", "dbt", "kafka", "java", "scala",
    "golang", "rust", "c#", ".net", "ruby", "php", "kotlin", "swift", "graphql", "microservices", "distributed systems", "langchain", "langgraph",
    "llamaindex", "vector database", "pinecone", "weaviate", "pgvector", "elasticsearch", "redis", "next.js", "vue", "angular",
    "machine learning", "deep learning", "nlp", "computer vision", "data science", "statistics", "phd", "security clearance",
    "sc clearance", "power bi", "tableau", "salesforce", "sap", "servicenow", "uipath", "power automate", "copilot studio", "n8n",
    "make.com", "zapier", "git", "linux", "bash", "observability", "monitoring", "security", "gdpr", "iso 27001", "agile", "scrum",
    "product management", "pre-sales", "consulting", "technical leadership", "architecture", "system design", "testing", "tdd",
]  # fmt: skip


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9+#./ -]", " ", text.lower()).strip()


@cache
def _phrase(phrase: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])")


VOCAB = sorted(
    {norm(s) for syns in TRUE_TERMS.values() for s in syns} | {norm(c) for c in TRUE_TERMS} | {norm(v) for v in EXTRA_VOCAB},
    key=len,
    reverse=True,
)


def to_canon(term: str) -> str | None:
    phrase = norm(term)
    for canon, synonyms in TRUE_TERMS.items():
        if phrase == norm(canon) or any(_phrase(norm(s)).search(phrase) for s in synonyms):
            return canon
    return None


def extract(advert: str) -> tuple[list[str], list[str]]:
    """(required, nice-to-have) vocabulary terms in an advert. Terms after a 'nice to have' marker count as nice."""
    cut = NICE_MARK.search(advert)
    nice_zone = norm(advert[cut.start() :]) if cut else ""
    req_zone = norm(advert[: cut.start()]) if cut else norm(advert)
    found_req: list[str] = []
    found_nice: list[str] = []
    taken: set[str] = set()
    for vocab in VOCAB:
        if len(vocab) < 2:
            continue
        pattern = _phrase(vocab)
        canon = to_canon(vocab) or vocab
        if canon in taken:
            continue
        if pattern.search(req_zone):
            found_req.append(vocab)
            taken.add(canon)
        elif nice_zone and pattern.search(nice_zone):
            found_nice.append(vocab)
            taken.add(canon)
    return found_req, found_nice


def term_present(term: str, text: str) -> bool:
    """`text` is already normalised. Matches the phrase itself or any synonym of its canonical term."""
    phrase = norm(term)
    if not phrase:
        return False
    if _phrase(phrase).search(text):
        return True
    for canon, synonyms in TRUE_TERMS.items():
        if phrase in [norm(s) for s in synonyms] or norm(canon) == phrase:
            return any(_phrase(norm(s)).search(text) for s in [*synonyms, canon])
    return False


def score(required: list[str], nice: list[str], cv_text: str) -> tuple[int, list[str], list[str]]:
    """Weighted keyword match (required counts double). Returns (percent, required hits, nice hits)."""
    text = norm(cv_text)
    required_hits = [x for x in required if term_present(x, text)]
    nice_hits = [x for x in nice if term_present(x, text)]
    total = 2 * len(required) + len(nice)
    percent = round(100 * (2 * len(required_hits) + len(nice_hits)) / total) if total else 0
    return percent, required_hits, nice_hits


@dataclass(frozen=True)
class GapPlan:
    base_score: int
    required_hits: list[str]
    nice_hits: list[str]
    missing: list[str]
    gaps: list[str]  # known gaps: reported, never claimed
    candidates: list[str]  # canonical terms that could be added, pending fact-check
    wanted: list[str]  # canonical terms the CV already states (ordered first in the skills line)


def analyse(required: list[str], nice: list[str], base_cv: str) -> GapPlan:
    base_score, required_hits, nice_hits = score(required, nice, base_cv)
    matched = set(required_hits) | set(nice_hits)
    missing = [x for x in required + nice if x not in matched]
    gaps = [x for x in missing if any(g in norm(x) for g in KNOWN_GAPS)]
    candidates = list(dict.fromkeys(c for c in (to_canon(x) for x in missing if x not in gaps) if c))
    wanted = list(dict.fromkeys(c for c in (to_canon(x) for x in required_hits + nice_hits) if c))
    return GapPlan(base_score, required_hits, nice_hits, missing, gaps, candidates, wanted)


def fact_check_request(terms: list[str]) -> tuple[dict, dict]:
    """(questions, state) for one Jev call that checks every candidate term against the evidence."""
    questions = {
        f"t{i}": {
            "type": "noul",
            "instructions": f"Is the claim that Kaka has hands-on experience with '{t}' supported by his evidence?",
            "criteria": {"true": "Clearly supported by the evidence", "false": "Not supported, or only loosely related"},
        }
        for i, t in enumerate(terms)
    }
    return questions, {"evidence": config.EVIDENCE}


def supported_terms(answers: dict, terms: list[str]) -> list[str]:
    return [t for i, t in enumerate(terms) if float(answers.get(f"t{i}", {}).get("noul", 0)) >= FACT_CHECK_THRESHOLD]


def tailor(base: str, role_title: str, added: list[str], wanted: list[str]) -> tuple[str, str | None]:
    """Headline and skills order only. Returns (markdown, headline family used or None)."""
    family = next((v for k, v in TITLE_FAMILIES.items() if k in role_title.lower()), None)
    markdown = base
    if family:
        markdown = TAILOR_HEADLINE.sub(f"**{family}**", markdown, count=1)
    core = [*added, *(t for t in wanted if t and t not in added)]
    if core:
        line = CORE_LINE_PREFIX + ", ".join(dict.fromkeys(core)) + "  \n"
        markdown = markdown.replace(SKILLS_HEADING, SKILLS_HEADING + line, 1)
    return markdown, family


def page_fit_variants(markdown: str) -> Iterator[str]:
    """The CV as tailored, then with less relevant skills dropped, then with a shorter core line, to fit two pages."""
    yield markdown
    trimmed = DATA_LINE.sub("", markdown)
    yield trimmed
    yield CORE_LINE.sub(
        lambda m: m.group(1) + ", ".join(m.group(2).strip().split(", ")[:CORE_LINE_ITEMS]) + "  ",
        trimmed,
    )


def aggregate_gaps(jobs: list[StoredJob]) -> list[tuple[str, int, list[tuple[str, str]]]]:
    """Gap terms across matched jobs: (term, number of jobs, their keys), most common first."""
    wanted: dict[str, list[tuple[str, str]]] = {}
    for job in jobs:
        for term in job.ats_gaps:
            wanted.setdefault(term, []).append(job.key)
    ranked = sorted(wanted.items(), key=lambda entry: (-len(entry[1]), entry[0]))
    return [(term, len(keys), keys) for term, keys in ranked]
