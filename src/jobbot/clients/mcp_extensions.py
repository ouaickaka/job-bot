"""Client: the MCP protocol glue for two extensions that SDK 2.3.0 does not ship: Tasks and Skills.

Tasks (io.modelcontextprotocol/tasks, 2026-07-28): a tools/call may return a CreateTaskResult (resultType "task") instead of
its result, but only to a client that declared the extension on that request. The client then polls tasks/get. This
module owns the wire shapes; mcp_runs.py owns the state.

Skills (io.modelcontextprotocol/skills, 2026-07-28): skills/list and skills/get return manifests of SKILL.md files, and
the files are served as skill:// resources. Clients on older protocol versions still see the same files as resources.

The SDK's own Tasks support is not in 2.3.0 (only the MRTR input_required flow), so the methods are bound here with
Extension.methods and Extension.intercept_tool_call.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server.context import ServerRequestContext
from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, RequestParams

from jobbot.clients import mcp_runs
from jobbot.contracts import JobBotError

TASKS_ID = "io.modelcontextprotocol/tasks"
SKILLS_ID = "io.modelcontextprotocol/skills"
CLIENT_CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
MODERN = frozenset({"2026-07-28"})
SKILLS_DIR = Path(__file__).parent / "skills"
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_DESCRIPTION = 1024
CACHE_TTL_MS = 300_000


# ---------------------------------------------------------------- Tasks


def client_declares_tasks(meta: Any) -> bool:
    """True when this request carries the tasks extension in its per-request client capabilities."""
    capabilities = (meta or {}).get(CLIENT_CAPABILITIES_KEY) or {}
    return TASKS_ID in (capabilities.get("extensions") or {})


class TaskRef(RequestParams):
    task_id: str


class TaskUpdate(RequestParams):
    task_id: str
    input_responses: dict[str, Any] | None = None


def _as_protocol_error(error: JobBotError) -> MCPError:
    """A task the server does not know is a protocol error (-32602) that says how to recover, not a generic failure."""
    return MCPError(code=INVALID_PARAMS, message=str(error))


def _call_tool_result(run: mcp_runs.Run) -> dict[str, Any]:
    """The task's final result has the shape of the request's own result: a CallToolResult."""
    report = run.result or {}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": text}], "structuredContent": report, "isError": False}


def task_wire(run: mcp_runs.Run, *, created: bool = False) -> dict[str, Any]:
    """A Task as the extension defines it. The creation response uses resultType 'task'; polls use 'complete'."""
    body: dict[str, Any] = {
        "taskId": run.task_id,
        "status": run.status,
        "statusMessage": run.status_message,
        "createdAt": run.created_at,
        "lastUpdatedAt": run.updated_at,
        "ttlMs": mcp_runs.TASK_TTL_MS,
        "pollIntervalMs": mcp_runs.POLL_INTERVAL_MS,
    }
    if created:
        return {"resultType": "task", **body}
    body["resultType"] = "complete"
    if run.status == "completed":
        body["result"] = _call_tool_result(run)
    elif run.status == "failed":
        body["error"] = {"code": -32603, "message": run.error or "the run failed"}
    return body


async def _get_task(ctx: ServerRequestContext[Any, Any], params: TaskRef) -> dict[str, Any]:
    try:
        return task_wire(mcp_runs.get(params.task_id))
    except JobBotError as exc:
        raise _as_protocol_error(exc) from None


async def _update_task(ctx: ServerRequestContext[Any, Any], params: TaskUpdate) -> dict[str, Any]:
    # jobbot tasks never ask the client for input mid-run, so there is nothing to answer. Unknown ids are still an error.
    try:
        mcp_runs.get(params.task_id)
    except JobBotError as exc:
        raise _as_protocol_error(exc) from None
    return {"resultType": "complete"}


async def _cancel_task(ctx: ServerRequestContext[Any, Any], params: TaskRef) -> dict[str, Any]:
    try:
        mcp_runs.cancel(params.task_id)
    except JobBotError as exc:
        raise _as_protocol_error(exc) from None
    return {"resultType": "complete"}


class TasksExtension(Extension):
    """Task-capable jobs_run. The tool body decides whether to start a run; this class only shapes the response."""

    identifier = TASKS_ID

    def methods(self):
        return [
            MethodBinding("tasks/get", TaskRef, _get_task, protocol_versions=MODERN),
            MethodBinding("tasks/update", TaskUpdate, _update_task, protocol_versions=MODERN),
            MethodBinding("tasks/cancel", TaskRef, _cancel_task, protocol_versions=MODERN),
        ]

    async def intercept_tool_call(self, params, ctx, call_next):
        result = await call_next(ctx)
        started = getattr(result, "structured_content", None) or {}
        if isinstance(started, dict) and started.get("resultType") == "task":
            return task_wire(mcp_runs.get(started["taskId"]), created=True)
        return result


# ---------------------------------------------------------------- Skills


@dataclass(frozen=True)
class SkillFile:
    uri: str
    text: str
    digest: str
    size: int


@dataclass(frozen=True)
class Skill:
    name: str
    frontmatter: dict[str, str]
    files: tuple[SkillFile, ...]

    @property
    def uri(self) -> str:
        return f"skill://{self.name}/SKILL.md"

    def entry(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "frontmatter": dict(self.frontmatter),
            "resources": [{"uri": f.uri, "digest": f.digest, "size": f.size} for f in self.files],
        }


def parse_frontmatter(text: str, where: str) -> dict[str, str]:
    """The YAML-style block between the first two '---' lines. Only 'key: value' lines are used; keep values on one line."""
    if not text.startswith("---\n"):
        raise ValueError(f"{where}: SKILL.md must begin with a --- frontmatter block")
    end = text.find("\n---", 4)
    if end == -1:
        raise ValueError(f"{where}: frontmatter is not closed with ---")
    fields: dict[str, str] = {}
    for line in text[4:end].splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise ValueError(f"{where}: frontmatter line is not 'key: value': {line!r}")
        fields[key.strip()] = value.strip().strip("\"'")
    return fields


def load_skills(root: Path = SKILLS_DIR) -> list[Skill]:
    """Every folder under root with a SKILL.md, checked against the Agent Skills rules. Fails loudly on a bad skill."""
    skills: list[Skill] = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and (p / "SKILL.md").exists()):
        where = f"skill {folder.name}"
        text = (folder / "SKILL.md").read_text(encoding="utf-8")
        frontmatter = parse_frontmatter(text, where)
        name = frontmatter.get("name", "")
        if name != folder.name or len(name) > 64 or not SKILL_NAME.fullmatch(name):
            raise ValueError(f"{where}: name must equal the folder name, use lowercase and hyphens, and be at most 64 characters")
        description = frontmatter.get("description", "")
        if not description or len(description) > MAX_DESCRIPTION:
            raise ValueError(f"{where}: description must be present and at most {MAX_DESCRIPTION} characters")
        files = []
        for path in sorted(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
            body = path.read_text(encoding="utf-8")
            relative = path.relative_to(folder).as_posix()
            files.append(
                SkillFile(
                    uri=f"skill://{name}/{relative}",
                    text=body,
                    digest="sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest(),
                    size=len(body.encode("utf-8")),
                )
            )
        skills.append(Skill(name=name, frontmatter=frontmatter, files=tuple(files)))
    return skills


class SkillsListParams(RequestParams):
    cursor: str | None = None


class SkillGetParams(RequestParams):
    uri: str


def _listing(skills: list[Skill]) -> dict[str, Any]:
    return {"resultType": "complete", "skills": [s.entry() for s in skills], "ttlMs": CACHE_TTL_MS, "cacheScope": "public"}


class SkillsExtension(Extension):
    identifier = SKILLS_ID

    def __init__(self, skills: list[Skill] | None = None) -> None:
        self.skills = skills if skills is not None else load_skills()

    def methods(self):
        async def list_skills(ctx: ServerRequestContext[Any, Any], params: SkillsListParams) -> dict[str, Any]:
            return _listing(self.skills)

        async def get_skill(ctx: ServerRequestContext[Any, Any], params: SkillGetParams) -> dict[str, Any]:
            for skill in self.skills:
                if skill.uri == params.uri:
                    return {"resultType": "complete", "skill": skill.entry(), "ttlMs": CACHE_TTL_MS, "cacheScope": "public"}
            raise MCPError(code=INVALID_PARAMS, message=f"unknown skill {params.uri!r}; list them with skills/list")

        return [
            MethodBinding("skills/list", SkillsListParams, list_skills, protocol_versions=MODERN),
            MethodBinding("skills/get", SkillGetParams, get_skill, protocol_versions=MODERN),
        ]

    def resources(self):
        bindings = []
        for skill in self.skills:
            for file in skill.files:
                mime = "text/markdown" if file.uri.endswith(".md") else "text/plain"
                resource = TextResource(
                    uri=file.uri,
                    name=file.uri.removeprefix("skill://"),
                    description=f"Skill file from {skill.name}",
                    mime_type=mime,
                    text=file.text,
                )
                bindings.append(ResourceBinding(resource=resource))
        return bindings
