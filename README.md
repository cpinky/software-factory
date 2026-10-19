# CloudAgent

A sandboxed cloud coding agent, in the shape of Cursor's background/cloud
agents: give it a repo and a task, it works unattended inside an isolated
cloud sandbox (clone, edit, run tests, commit), you can watch it and send
follow-up messages while it's running, and it finishes by opening a pull
request.

It's built on:

- **[Amazon Bedrock AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/what-is-bedrock-agentcore.html)**
  for the sandbox. Each task runs in its own session, and each session gets
  a dedicated, isolated Firecracker microVM (its own filesystem, CPU,
  memory, network) that AWS provisions, keeps warm across follow-up
  messages for up to 8 hours, and tears down when you're done. That
  isolation is what makes this safe to point at a real repo and let it run
  shell commands unattended.
- **[Strands Agents](https://strandsagents.com/)** for the agent loop
  (tool-use loop, streaming), running **Claude Sonnet 5** via Bedrock.
- A small set of tools: `shell`, `read_file`/`write_file`/`list_dir`,
  `open_pull_request` (pushes the branch, opens a PR via the GitHub API), and
  `start_preview_server`/`screenshot_preview`/`stop_preview_server`, which run
  the repo's web app in the sandbox and screenshot it with headless Chromium
  so the agent can see the UI it's building.

## How it fits together

```
 cloudagent CLI                    AgentCore Runtime
┌───────────────┐  invoke_agent_   ┌──────────────────────────────┐
│ start/followup│─runtime(session)─▶  one dedicated microVM per    │
│ streams NDJSON│◀── stream ───────│  session, running agent/main.py│
└───────────────┘                 │                               │
                                   │  Strands Agent (Claude Sonnet 5)│
                                   │   tools: shell, files, github  │
                                   │  git checkout at /app/workspace│
                                   └──────────────────────────────┘
```

A session's first message must include `repo_url` (and optionally
`base_branch`); the agent clones it, creates a working branch, and works
the task. Every subsequent message in that same session (`cloudagent
followup`) is routed by AgentCore Runtime to that same warm microVM, so the
checkout, git history, and the agent's conversation memory are all still
there - that's what lets you steer a running task instead of just firing
one-shot prompts at it.

## Project layout

```
agent/                 the code that runs inside the sandbox
  main.py                 AgentCore Runtime entrypoint (BedrockAgentCoreApp)
  coding_agent.py          Strands Agent + system prompt
  workspace.py             repo clone / branch handling
  secrets.py                GitHub token lookup (Secrets Manager or env)
  terminal.py               streams user commands (the desktop Terminal tab)
  preview.py                background dev server + Playwright screenshots
  tools/{shell,files,github,preview}.py
cli/                    the client you run locally
  main.py                  start / followup / sessions / stop
deploy/
  deploy.sh                ECR + IAM + build/push + create/update runtime
  create_runtime.py        boto3 create_agent_runtime/update_agent_runtime
Dockerfile              ARM64 image (required by AgentCore Runtime)
```

## Prerequisites

- An AWS account with Bedrock model access enabled for Claude Sonnet 5
  (`us.anthropic.claude-sonnet-5`) and AgentCore Runtime available in your
  region.
- `aws` CLI configured, Docker with `buildx`, Python 3.11+.
- A GitHub token (classic PAT with `repo` scope, or a fine-grained token
  with Contents + Pull requests write access) for the repos you'll point
  this at.

## Setup

1. **Store the GitHub token in Secrets Manager:**

   ```bash
   aws secretsmanager create-secret \
     --name cloudagent/github-token \
     --secret-string "ghp_..."
   ```

2. **Configure:**

   ```bash
   cp .env.example .env
   # edit .env: AWS_REGION, ECR_REPOSITORY, GITHUB_TOKEN_SECRET_ID, etc.
   ```

3. **(Optional) test the agent locally first**, without AWS deployment -
   only needs Bedrock model access:

   ```bash
   pip install -r requirements.txt
   export AWS_REGION=us-west-2
   export GITHUB_TOKEN=ghp_...          # skips Secrets Manager for local runs
   export WORKSPACE_ROOT=/tmp/cloudagent-workspace
   python -m agent.main
   # in another terminal:
   curl -s http://localhost:8080/ping
   curl -s -X POST http://localhost:8080/invocations -H 'Content-Type: application/json' -d '{
     "prompt": "Add a CONTRIBUTING.md explaining how to run the tests.",
     "repo_url": "https://github.com/your-org/your-repo",
     "base_branch": "main"
   }'
   ```

   Watch the NDJSON stream to confirm the event shapes match what
   `cli/main.py`'s `_print_event` expects - `strands-agents`' exact
   streaming event keys can vary by version, so this is worth eyeballing
   once before deploying.

4. **Deploy:**

   ```bash
   ./deploy/deploy.sh
   ```

   This creates the ECR repo, an IAM execution role
   (`CloudAgentRuntimeRole`), builds and pushes the ARM64 image, and
   creates (or updates, on re-run) the AgentCore Runtime. It prints an
   `agentRuntimeArn` at the end - export it:

   ```bash
   export CLOUDAGENT_ARN='arn:aws:bedrock-agentcore:...'
   ```

## Usage

```bash
# kick off a task in a fresh sandbox
python -m cli.main start fix-login \
  --repo https://github.com/your-org/your-repo \
  --task "The login form doesn't handle empty passwords - fix it and add a test."

# watch it work, then steer it while the session is still warm
python -m cli.main followup fix-login "also update the CHANGELOG"

# see what's running
python -m cli.main sessions

# tear down the sandbox early (otherwise it idles out / hits maxLifetime)
python -m cli.main stop fix-login
```

If you installed the project (`pip install -e .`), `cloudagent` is
available directly in place of `python -m cli.main`.

## Customizing the sandbox

The Dockerfile is the sandbox's OS image - it only has `git` and
`build-essential` installed by default. If the repos you're pointing this
at need Node, Go, a JDK, etc., add them there; anything installed in the
image is available to every task.

## Security notes

- The GitHub token is fetched from Secrets Manager at runtime using the
  execution role's credentials, not baked into the image.
- Give the execution role (`deploy/deploy.sh` creates
  `CloudAgentRuntimeRole`) only what it needs - the generated policy scopes
  ECR pulls and the Secrets Manager read to this project's specific
  resources.
- The agent has an unrestricted shell inside its sandbox by design (that's
  how it runs builds/tests/git); the isolation boundary is the microVM
  itself, not anything inside it. Don't reuse a session's sandbox across
  repos you don't want to share blast radius, and treat the GitHub token's
  scope as the actual permission boundary on what the agent can affect
  outside the sandbox.

## Known caveats

AgentCore Runtime (and its control-plane API, `bedrock-agentcore-control`)
is a fast-moving preview-era AWS service as of this writing. A few things
in here are best-effort against the current docs and may need small
adjustments against whatever SDK version you actually install:

- The exact NDJSON event shape `agent.stream_async()` yields (handled in
  `cli/main.py:_print_event`) - verify with the local curl test above.
- `create_runtime.py`'s use of `list_agent_runtimes` / `update_agent_runtime`
  to make `deploy.sh` idempotent - check `aws bedrock-agentcore-control
  help` if a field name has moved.

## Desktop app

A native macOS app over the same runtime calls as the CLI: start tasks, watch
the agent work live, review the diff, and open the PR when you're happy.

```bash
.venv/bin/pip install -e '.[desktop]'
.venv/bin/cloudagent-desktop          # run it directly, or:
./desktop/make_app.sh                 # install ~/Applications/CloudAgent.app
```

Set the runtime ARN in Settings on first launch (stored in
`~/.cloudagent/config.json`). Sessions are shared with the CLI
(`~/.cloudagent/sessions.json`); conversations are saved per session in
`~/.cloudagent/transcripts/`. Shortcuts: ⌘N new task, ⌘1–⌘4 conversation/changes/terminal/preview,
⌘, settings. Logs from the installed app go to `~/.cloudagent/desktop.log`.

The **Terminal** tab (⌘3) runs commands in the task's sandbox checkout and
streams stdout/stderr live, with ANSI colors, exit codes, a Stop button (⌃C),
and per-session history. From the CLI: `cloudagent run <session> -- <command>`
(exits with the command's exit code; Ctrl-C stops it remotely). Commands run
with the runtime's IAM role, the same as the agent's own shell tool, and can't
start while the agent is mid-turn (or vice versa). Don't start long-lived
servers here; use the Preview tab.

The **Preview** tab (⌘4) shows the repo's web app (for a plain-language walkthrough of how it works, see [docs/how-previews-work.md](docs/how-previews-work.md)). The sandbox runs the dev
server in the background (it suggests a command from `package.json`,
`manage.py`, etc.) and takes screenshots of it with headless Chromium at
desktop, tablet, or phone size, optionally full page, along with console
errors and failed requests. When the agent works on UI it starts the server and
screenshots its own work, and those screenshots appear in the conversation
and in the tab's history. Screenshots are saved in `~/.cloudagent/previews/`.
There's no port forwarding: the app is only reachable from inside the sandbox,
and only images leave it. The server stops when the sandbox idles out; a running
server doesn't keep the session alive.
