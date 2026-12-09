# Runs the job bot (CLI and MCP server) on Linux. Secrets and personal files are mounted at run time, never copied in.
FROM python:3.13-slim

# WeasyPrint needs Pango and a font. fonts-liberation keeps the CV's Arial/Helvetica fallback identical on Linux.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-liberation \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock README.md config.toml ./
COPY src ./src
RUN uv sync --frozen --no-dev

ENTRYPOINT ["jobbot"]
CMD ["--help"]
