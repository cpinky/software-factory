# How web app previews work

A plain-language guide to the Preview feature: what runs where, why
`localhost` shows up, and what to check when something goes wrong.

---

## The short version

When you (or the agent) preview a web app:

1. The **AgentCore sandbox** (the cloud microVM your task runs in) starts
   your app's **web server**, e.g. `npm run dev` or `python3 -m http.server 4173`.
2. A **headless Chromium browser**, also inside the sandbox, loads the page
   from that server, runs its HTML/CSS/JavaScript, and draws it into a JPEG.
3. **Only the JPEG** is sent back to your Mac, where the desktop app shows it.

Nothing runs on your Mac except the desktop app displaying the picture. Your
Mac never connects to the web server.

---

## The picture

```
┌──────────────── AgentCore sandbox (one microVM per task) ────────────────┐
│                                                                          │
│  1. Web server  (e.g. "python3 -m http.server 4173")                     │
│     Listens on port 4173 and hands out index.html, style.css, ...        │
│                  ▲                                                       │
│                  │  "GET /index.html"   (to http://localhost:4173)       │
│                  │                                                       │
│  2. Chromium  (a real browser with no screen: "headless")                │
│     Requests the page, runs its JS/CSS, draws it into a JPEG in memory   │
│                  │                                                       │
└──────────────────┼───────────────────────────────────────────────────────┘
                   │  only the JPEG (plus title, HTTP status, console errors)
                   ▼
        Your Mac: AWS Software Factory desktop app shows the image
                  (saved in ~/.cloudagent/previews/)
```

---

## Why two programs? (server + browser)

Showing a web page always takes two things:

| Program | Job | In our setup |
|---|---|---|
| **Web server** | Hands out the page's files when asked. For frameworks (React, Vite, Next...) it also compiles the code on the fly. | Started by `start_preview_server` (agent) or the "Start the app" form (you). |
| **Browser** | Asks the server for the page, runs it, and draws it. | Headless Chromium, run by `screenshot_preview` (agent) or the Capture button (you). |

The server is how the browser gets the page in the first place. Without it,
Chromium has nothing to load. The screenshot is the output; the server is
part of how the output gets made.

---

## What `localhost:4173` means (and why it isn't on your Mac)

`localhost` isn't a fixed computer. It means **"the machine this program is
running on."** Its meaning depends on who is asking:

- A browser **on your Mac** opening `localhost:4173` looks **on your Mac**.
- Chromium **inside the sandbox** opening `localhost:4173` looks **inside the sandbox**.

Only the sandbox's Chromium ever uses that address. So:

- `localhost:4173` = port 4173 **inside the sandbox**, where the app's server is listening.
- If you type `localhost:4173` into Safari on your Mac, you'll get "can't
  connect". Nothing on your Mac is serving it, and there's no connection from
  your Mac into the sandbox's ports.
- The Preview tab shows `localhost:4173/...` only to tell you which page and
  port the screenshot came from. It's the address *as seen from inside the
  sandbox*.

The port number (4173, 5173, 3000, 8000...) is just whichever port the app's
server chose or was told to use. **Port 8080 is taken** by the sandbox's own
server (the one AgentCore talks to), so apps can't use it.

---

## Why screenshots instead of a live page?

AgentCore only lets requests into the sandbox through one door: the
"invoke" call on port 8080, which is how your messages, terminal commands,
and preview requests reach the agent. You can't open other ports from
outside, so a live page can't be shown directly. The options considered
were:

- **A. Screenshots** (what we built): the sandbox renders the page and sends
  back an image. Simple and safe, and the agent can look at the images to
  check its own UI work. Not interactive.
- **B. A relay:** a small server on your Mac forwards each browser request
  through the invoke call and back. Interactive, but slow (each file makes a
  round trip to AWS), and hot reload/websockets don't work.
- **C. A public tunnel** (ngrok, cloudflared): fully interactive, but it puts
  an unreviewed app on a public URL. Avoided for security.

---

## The two ways a screenshot happens

### 1. The agent takes one (while it works)

The agent has three tools (`agent/tools/preview.py`):

- `start_preview_server(command, port)`: starts the app in the background
  and waits until it's listening.
- `screenshot_preview(path, viewport, full_page)`: loads the page in
  Chromium and returns the image **to the model**, so the agent can see it,
  plus console errors and failed requests.
- `stop_preview_server()`

Its instructions tell it to screenshot any visual work, fix what looks wrong,
and leave the server running for you. Each screenshot it takes is also
streamed to the desktop app, where it shows up as a card in the conversation
and in the Preview tab's history.

### 2. You take one (Preview tab)

1. Open a task and go to **Preview (⌘4)**.
2. If the app isn't running, the tab shows a form with a suggested command
   and port (guessed from `package.json`, `manage.py`, etc.). Click **Start
   the app**. Installs can take a few minutes.
3. Type a path in the address bar (`/`, `/settings`, `/search?q=shoes`),
   choose desktop, tablet or phone, optionally tick **Full page**, and
   press **Capture** (or Enter).

Under each screenshot: the page title, the HTTP status, the size, who took
it, and a red "N problems" badge if there were console errors or failed
requests. Click the badge to see them.

---

## Where `start_preview_server` comes from (how agent tools work)

`start_preview_server`, `screenshot_preview`, and `stop_preview_server` are
**tools we wrote**. They aren't built into AgentCore, Claude, or Chromium,
and they aren't shell commands you can type in a terminal. Each is a Python
function in `agent/tools/preview.py`:

```python
@tool
def start_preview_server(command: str, port: int, timeout: int = 180) -> str:
    """Start the repo's web app (dev server) in the background so you can take
    screenshots of it with screenshot_preview. ..."""
    return _format_status(preview.start(command, port, timeout))
```

### How a Python function becomes something the agent can use

The agent loop is built on **Strands Agents**, a library for building Claude
agents. Its `@tool` decorator turns an ordinary function into a tool:

1. **Strands reads the function.** It takes the name (`start_preview_server`),
   the docstring (what it's for), and the arguments (`command: str`,
   `port: int`), and turns them into a short description Claude can read.
2. **The function is registered with the agent.** In `agent/coding_agent.py`
   it's in the agent's tool list, alongside the others:
   ```python
   tools=[shell, read_file, write_file, list_dir, open_pull_request,
          start_preview_server, screenshot_preview, stop_preview_server]
   ```
3. **Claude gets a menu of tools.** Each request the agent sends to Claude
   (on Bedrock) includes these descriptions. Claude can't run anything itself;
   it can only reply "I'd like to call `start_preview_server` with
   `{"command": "python3 -m http.server 4173", "port": 4173}`". That's the
   line you see in the conversation.
4. **Strands runs the actual Python function** inside the sandbox with those
   arguments, and sends the result back to Claude (e.g. "running: True,
   listening: True, url: http://localhost:4173").
5. **Claude reads the result and decides what's next,** e.g. calling
   `screenshot_preview`.

The name is just the Python function's name. Claude chose to call it because
the docstring says what the tool does and when to use it. The agent's
instructions in `coding_agent.py` also tell it to use this tool for UI work
and not to start servers with `shell` (which would block until it times out).

### Where the real work happens

The tool function is a thin wrapper. The real logic is `preview.start()` in
`agent/preview.py`, which:

- launches your command as a background process in the repo folder,
- saves its output to a log file (`/tmp/cloudagent-preview.log` in the sandbox),
- checks every half second until the port accepts connections (or the process
  crashes, or the wait times out),
- and returns the status.

The Preview tab's **Start the app** button uses the **same** `preview.start()`
by a different route. The desktop app sends a `preview_start` action to the
sandbox (handled in `agent/main.py`) instead of going through Claude. So you
and the agent share one server: whoever starts it, both can screenshot it.

```
Agent path:    Claude ──"call start_preview_server"──▶ Strands ──▶ tools/preview.py ─┐
                                                                                     ├─▶ preview.start()
Your path:     Preview tab ──invoke {"action": "preview_start"}──▶ main.py ──────────┘
```

All of the agent's tools work this way, including the older `shell`,
`read_file`, `write_file`, `list_dir`, and `open_pull_request` in
`agent/tools/`.

---

## What you can and can't preview

**You can:**
- Any page reachable by URL: routes, query strings, hash routes.
- Different screen sizes, and the whole scrollable page.
- JavaScript errors and failed requests (shown even when the page looks fine).
- API responses: use the Terminal tab while the server runs, e.g.
  `curl -s localhost:5173/api/items`. That `localhost` is also the sandbox,
  because the terminal runs there too.

**You can't (yet):**
- Click, type, fill forms, open menus/modals, or log in. Screenshots are
  "load the URL, then capture." A possible future addition is a "steps"
  option (click this, type that, then screenshot), which Playwright supports.

---

## Life cycle and limits

- **One server per task.** It keeps running between messages until it's
  stopped, replaced, or the sandbox shuts down.
- **The sandbox shuts down after 15 minutes idle.** The server goes with it.
  A running server does **not** keep the sandbox awake. Old screenshots stay
  viewable on your Mac.
- **Screenshots aren't live.** Capture again to see changes.
- **Cost:** each screenshot the agent looks at adds roughly 1,500 tokens
  (desktop size) to its context.
- **Storage:** the last 60 screenshots per task are kept in
  `~/.cloudagent/previews/<session id>/` and deleted when you remove the task.

---

## What happened with the `ReadTimeoutError` (Sept 28, 2026)

**Symptom:** the conversation ended with
`ReadTimeoutError ... bedrock-agentcore ... Read timed out` right after
`screenshot_preview`.

**Cause:** two timeouts that didn't match.
1. The desktop app's AWS client (boto3) gives up if a response stream is
   silent for **60 seconds** (its default).
2. The very first Chromium launch in a fresh sandbox took about **110
   seconds** (cold start). While a tool runs, the sandbox sends nothing, so
   the app decided the connection was dead.

The agent's work wasn't lost. It kept going in the sandbox and committed
everything. Only the desktop app's view was cut off.

**Fixes (deployed as runtime version 7):**
- **Heartbeat:** the sandbox sends a `{"type": "heartbeat"}` event after
  every 15 seconds of silence, so a slow tool never looks like a dead
  connection (`agent/main.py`, `_with_heartbeat`).
- **Warm-up:** right after cloning the repo, the sandbox launches Chromium
  once in the background, so the first real screenshot is fast
  (`agent/preview.py`, `warm_up`). The first screenshot went from ~110s to ~10s.
- **Client timeout:** the app now waits up to 5 minutes and **never retries**
  an invoke, since a retry would send the same prompt or command twice
  (`cli/runtime.py`).
- The agent is told not to use port 8080.

**Note:** tasks started before a deploy keep running the old sandbox image.
Only new tasks get the new one. Code changes to the desktop app need an app
restart.

---

## Troubleshooting

| What you see | Likely cause / fix |
|---|---|
| Tools show as raw names with JSON (e.g. `start_preview_server {"command": ...}`), no Preview tab | The desktop app is running old code. Quit and reopen it. |
| "The app exited with code N before it opened port P" | The start command failed. Read the server log shown under the error (missing dependency, wrong command, wrong port). |
| "Something is already listening on port P" | Pick another port (and never 8080). |
| "The server didn't open port P within Ns" | The app is slow to boot or listens on a different port than you entered. Check the log (⋯ menu → Show server log). |
| Screenshot shows "Directory listing for /" | The static file server is running but there's no `index.html` at that path. Try the right path. |
| "This sandbox has shut down" | The task idled out (15 min). Start a new task; pushed branches and PRs are safe. |
| `ReadTimeoutError` | Should be fixed (see above). If it happens again, check the runtime is on the latest version and the app was restarted. |

---

## Where the code lives

| File | What it does |
|---|---|
| `agent/preview.py` | Starts/stops the background server, takes screenshots with Playwright + Chromium, warm-up. Runs in the sandbox. |
| `agent/tools/preview.py` | The three agent tools. |
| `agent/main.py` | Runtime entrypoint: `preview_*` actions for the desktop app, turns agent screenshots into `preview` events, heartbeats. |
| `agent/coding_agent.py` | The agent's instructions (when to screenshot). |
| `Dockerfile` | Installs Node.js 22 and Playwright's Chromium into the sandbox image. |
| `cli/runtime.py` | The AWS client both the CLI and desktop app use (timeouts, no retries). |
| `desktop/app.py` | Desktop backend: preview calls, saves screenshots to `~/.cloudagent/previews/`. |
| `desktop/ui/app.js`, `styles.css`, `index.html` | The Preview tab and the screenshot cards in the conversation. |
| `desktop/ui/scenes.js` | The illustrated scenes, including "the studio" for the Preview tab. |

## Deploying changes

- **Sandbox code** (`agent/`, `Dockerfile`, `requirements.txt`): run
  `./deploy/deploy.sh` (needs Docker Desktop running). It builds the ARM64
  image, pushes it to ECR, and updates the AgentCore runtime (a few minutes).
  New tasks get the new image.
- **Desktop app code** (`desktop/`, `cli/`): just restart the desktop app.
