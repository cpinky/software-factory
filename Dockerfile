# Amazon Bedrock AgentCore Runtime requires linux/arm64 images that expose
# POST /invocations and GET /ping on port 8080. BedrockAgentCoreApp provides
# both automatically; this image just needs the OS-level toolchain the agent
# will use to work on real repos (git, build tools) plus our Python deps.
FROM --platform=linux/arm64 python:3.12-slim

WORKDIR /app

# Base toolchain available to every task. Extend this list (or add stages)
# for whatever languages/runtimes the repos you point this agent at need -
# e.g. nodejs/npm, golang, a JDK. Keep it minimal otherwise: this image is
# the whole "sandbox", so anything installed here is available to every task.
RUN apt-get update && apt-get install -y --no-install-recommends \
        git \
        curl \
        ca-certificates \
        build-essential \
        procps \
    && rm -rf /var/lib/apt/lists/*

# Node.js, so the agent can install, build, and run JavaScript web apps.
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && corepack enable \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Headless Chromium (plus its system libraries) for web app previews:
# agent/preview.py screenshots the repo's running dev server with it.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
RUN playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# ruff is the linter the factory's quality gate runs for Python repos that
# configure it; repos bring their other dev tools via their own manifests.
RUN pip install --no-cache-dir ruff

# uv installs a repo's Python dependencies at the start of every task, several times faster than pip
# (agent/checks.py falls back to pip). There is no virtualenv here: it installs into the image's Python.
RUN pip install --no-cache-dir uv
ENV UV_SYSTEM_PYTHON=1

COPY agent ./agent
# Shared with the orchestration Lambdas: the work-item store (locks), tracker
# adapters and planner that unattended factory runs use from inside the sandbox.
COPY factory ./factory

# Each AgentCore Runtime session gets its own dedicated, isolated microVM,
# so a single fixed workspace path is safe - it's never shared across
# sessions/tasks.
ENV WORKSPACE_ROOT=/app/workspace
RUN mkdir -p ${WORKSPACE_ROOT}

EXPOSE 8080

CMD ["python", "-m", "agent.main"]
