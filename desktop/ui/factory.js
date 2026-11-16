// The Factory side of the app: projects, the board of work items, one item's
// history, and the controls that steer the deployed factory. app.js owns the
// window and the Tasks side; it calls window.Factory.enter()/leave() when the
// sidebar switch changes and shares its helpers through window.CA.
(() => {
  "use strict";

  const { $, $$, esc, api, call, toast, errMsg, copyText, timeAgo, repoShort, ICONS, world, confirmDialog, openModal, closeModals } = window.CA;

  const POLL_MS = 5000;

  const F = {
    active: false,
    overview: null,        // factory_overview()
    project: null,         // selected project id, or null for the overview
    tab: "board",
    board: null,           // factory_board(project)
    activity: null,
    backlog: null,         // factory_backlog(project): open issues not yet handed to agents
    repoMode: "existing",  // connect form: use an existing GitHub repo, or create one
    owners: null,          // factory_github_owners(), for the "create a repo" form
    backlogItem: null,     // id of the backlog issue open in the drawer (not yet a work item)
    item: null,            // id of the item open in the drawer
    itemProject: null,
    detail: null,          // factory_item(...)
    openEvents: new Set(), // expanded timeline rows, survives re-renders
    seen: {},              // project -> { item id -> status }, to notice transitions
    busy: new Set(),       // buttons mid-request
    describe: {},          // project -> text in the board's "describe a task" box
    timer: null,
    sig: {},               // region -> last rendered JSON, to skip identical re-renders
    related: { for: null, list: [], candidates: null, suggested: [], error: "" },   // Settings: the project's related repos
    issueKind: "task",
    trackerType: "github",
  };

  const IC = {
    play: '<svg viewBox="0 0 16 16"><path d="M5 3.5v9l7.5-4.5z" fill="currentColor"/></svg>',
    pause: '<svg viewBox="0 0 16 16"><path d="M5 3.5v9M11 3.5v9" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>',
    sync: '<svg viewBox="0 0 16 16"><path d="M13 8a5 5 0 1 1-1.5-3.55M13 2.5V5h-2.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    plus: '<svg viewBox="0 0 16 16"><path d="M8 3v10M3 8h10" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>',
    close: '<svg viewBox="0 0 16 16"><path d="m4 4 8 8m0-8-8 8" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>',
    link: '<svg viewBox="0 0 16 16"><path d="M9 3h4v4M13 3 7.5 8.5M11.5 9.5v3h-8v-8h3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    clock: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.75" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M8 5v3.2l2 1.3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>',
    dot: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="3" fill="currentColor"/></svg>',
    lock: '<svg viewBox="0 0 16 16"><rect x="3.5" y="7" width="9" height="6.5" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>',
    eye: '<svg viewBox="0 0 16 16"><path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.4"/><circle cx="8" cy="8" r="2" fill="none" stroke="currentColor" stroke-width="1.4"/></svg>',
  };

  // Columns of the board, left to right.
  const COLUMNS = [
    { key: "plans", title: "Plans", statuses: ["PLANNED"], empty: "", optional: true },
    { key: "queued", title: "Queued", statuses: ["READY"], empty: "Nothing queued. Agents start on what lands here." },
    { key: "working", title: "Working", statuses: ["CLAIMED", "RUNNING"], empty: "No agents at work." },
    { key: "review", title: "In review", statuses: ["IN_REVIEW"], empty: "Finished work waiting for you shows up here." },
    { key: "attention", title: "Needs attention", statuses: ["FAILED"], empty: "Nothing has failed." },
    { key: "done", title: "Done", statuses: ["DONE", "CANCELLED"], empty: "Merged work lands here." },
  ];
  const STATUS_LABEL = {
    READY: "Queued", CLAIMED: "Starting", RUNNING: "Working", IN_REVIEW: "In review", PLANNED: "Planned",
    DONE: "Done", FAILED: "Failed", CANCELLED: "Cancelled",
  };
  const TASK_STEPS = [["context", "Context"], ["coding", "Code"], ["verifying", "Verify"], ["reviewing", "Review"], ["publishing", "Publish"]];
  const PRD_STEPS = [["context", "Context"], ["planning", "Plan"], ["creating", "Sub-tasks"]];
  const PHASE_LABEL = {
    context: "Gathering context", coding: "Writing code", verifying: "Running checks", fixing: "Fixing failures",
    reviewing: "Agent review", publishing: "Opening pull request", planning: "Planning", creating: "Creating sub-tasks",
  };
  const TRACKER_LABEL = { github: "GitHub Issues", jira: "Jira", linear: "Linear" };

  // ---------------------------------------------------------------- helpers
  const ref = (id) => (/^\d+$/.test(String(id)) ? `#${id}` : String(id));
  const project = (id = F.project) => F.overview?.projects?.find((p) => p.id === id) || null;
  const firstLine = (t) => (t || "").split("\n").find((l) => l.trim())?.trim() || "";
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const fmtTokens = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(n || 0));
  const fmtBytes = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : n >= 1e3 ? `${Math.round(n / 1e3)} KB` : `${n} B`);

  /** Set innerHTML only when it changed, so polling doesn't reset scroll or hover. */
  function paint(el, html, key) {
    if (F.sig[key] === html) return false;
    F.sig[key] = html;
    el.innerHTML = html;
    return true;
  }

  /** Which step of the pipeline an item is on: -1 before it starts. */
  function stepIndex(item) {
    const steps = item.kind === "prd" ? PRD_STEPS : TASK_STEPS;
    const phase = item.phase === "fixing" ? "verifying" : item.phase;
    return steps.findIndex(([k]) => k === phase);
  }

  function slotsHtml(p) {
    const pips = Array.from({ length: Math.min(p.max_agents, 12) }, (_, i) => `<i class="${i < p.busy ? "on" : ""}"></i>`).join("");
    return `<span class="slots" title="${p.busy} of ${p.max_agents} agent slots in use"><span class="pips">${pips}</span>${p.busy}/${p.max_agents} agents</span>`;
  }

  async function act(key, fn) {
    if (F.busy.has(key)) return;
    F.busy.add(key);
    try { return await fn(); } catch { /* call() already showed it */ } finally { F.busy.delete(key); }
  }

  // ---------------------------------------------------------------- loading
  async function loadOverview() {
    let overview;
    try { overview = await api().factory_overview(); } catch (e) { overview = { connected: false, error: errMsg(e), projects: [], working: [] }; }
    F.overview = overview;
    if (F.project && !project()) { F.project = null; F.board = null; closeDrawer(); }
    renderSidebar();
    renderShell();
  }

  async function loadBoard() {
    if (!F.project) return;
    const id = F.project;
    let board;
    try { board = await api().factory_board(id); } catch { return; }
    if (F.project !== id) return;
    noticeTransitions(id, board.items);
    F.board = board;
    if (F.tab === "board") renderBoard();
  }

  async function loadActivity() {
    if (!F.project) return;
    const id = F.project;
    try { F.activity = await api().factory_activity(id); } catch { return; }
    if (F.project === id && F.tab === "activity") renderActivity();
  }

  async function loadBacklog(force = false) {
    if (!F.project) return;
    const id = F.project;
    try { F.backlog = await api().factory_backlog(id, force); } catch { return; }
    if (F.project !== id) return;
    if (F.tab === "board") renderBoard();
    if (F.backlogItem) renderBacklogDrawer();
  }

  async function loadItem() {
    if (!F.item) return;
    const [pid, id] = [F.itemProject, F.item];
    let detail;
    try { detail = await api().factory_item(pid, id); } catch (e) {
      if (!F.detail) { toast(errMsg(e), "error"); closeDrawer(); }
      return;
    }
    if (F.item !== id || F.itemProject !== pid) return;
    F.detail = detail;
    renderDrawer();
  }

  /** Say so when a pull request opens or an item fails while you're watching. */
  function noticeTransitions(pid, items) {
    const before = F.seen[pid];
    const now = Object.fromEntries(items.map((i) => [i.item_id, i.status]));
    F.seen[pid] = now;
    if (!before) return;
    for (const item of items) {
      const was = before[item.item_id];
      if (!was || was === item.status) continue;
      if (item.status === "IN_REVIEW") { toast(item.awaiting_approval ? `${ref(item.item_id)} ${item.title || ""} is ready for you to review` : `Pull request opened for ${ref(item.item_id)} ${item.title || ""}`, "success"); world?.celebrate(); }
      else if (item.status === "FAILED") toast(`${ref(item.item_id)} failed and needs a person`, "error");
      else if (item.status === "DONE") toast(`${ref(item.item_id)} merged`, "success");
      else if (item.status === "PLANNED") toast(`${ref(item.item_id)} planned into ${plural(item.plan_issues.length, "sub-task")}`, "success");
      else if (item.status === "RUNNING" || item.status === "CLAIMED") world?.ping();
    }
  }

  async function refresh() {
    await loadOverview();
    if (!F.overview?.connected) return;
    const jobs = [];
    if (F.project && F.tab === "board") jobs.push(loadBoard(), loadBacklog());
    if (F.project && F.tab === "activity") jobs.push(loadActivity());
    if (F.item) jobs.push(loadItem());
    await Promise.all(jobs);
  }

  function startPolling() {
    stopPolling();
    F.timer = setInterval(() => { if (F.active && !document.hidden) refresh(); }, POLL_MS);
  }
  function stopPolling() { clearInterval(F.timer); F.timer = null; }

  // ---------------------------------------------------------------- sidebar
  function renderSidebar() {
    const o = F.overview;
    const el = $("#f-project-list");
    if (!o?.connected) { paint(el, `<div class="empty-list">Not connected</div>`, "side"); return; }
    if (!o.projects.length) { paint(el, `<div class="empty-list">No projects yet.<br><button class="meta-link" data-connect>Connect one</button> to start.</div>`, "side"); return; }
    const queued = (p) => p.counts.READY;
    const sub = (p) => {
      const bits = [repoShort(p.repo_url)];
      if (queued(p)) bits.push(`${queued(p)} queued`);
      if (p.counts.IN_REVIEW) bits.push(`${p.counts.IN_REVIEW} in review`);
      return bits.map(esc).join(" · ") + (p.counts.FAILED ? ` · <span class="pr" style="color:var(--red)">${p.counts.FAILED} failed</span>` : "");
    };
    const row = (p) => `
      <button class="session-item${p.id === F.project ? " active" : ""}" data-project="${esc(p.id)}" title="${esc(p.id)} · ${esc(repoShort(p.repo_url))}">
        <span class="initial" aria-hidden="true">${esc(p.id.slice(0, 2))}</span>
        <span class="dot ${p.paused || o.paused ? "paused" : p.busy ? "running" : "idle"}"></span>
        <span class="title">${esc(p.id)}</span>
        <span class="time slots">${p.busy}/${p.max_agents}</span>
        <span class="sub">${sub(p)}</span>
      </button>`;
    const total = o.working.length;
    paint(el, `
      <button class="session-item${F.project ? "" : " active"}" data-project="" title="All projects">
        <span class="initial" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M2.5 2.5h4.5v4.5H2.5zM9 2.5h4.5v4.5H9zM2.5 9h4.5v4.5H2.5zM9 9h4.5v4.5H9z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg></span>
        <span class="dot ${o.paused ? "paused" : total ? "running" : "idle"}"></span>
        <span class="title">All projects</span>
        <span class="time"></span>
        <span class="sub">${o.paused ? "Factory paused" : total ? `${plural(total, "agent")} working` : "Idle"}</span>
      </button>
      <div class="group-label side-group"><span>Projects</span><button class="side-add" data-connect title="Connect a project" aria-label="Connect a project">${IC.plus}</button></div>${o.projects.map(row).join("")}`, "side");
  }

  // ---------------------------------------------------------------- shell
  function renderShell() {
    const o = F.overview;
    const offline = !o?.connected;
    const empty = !offline && !o.projects.length;
    $("#f-loading").hidden = true;
    $("#f-offline").hidden = !offline;
    $("#f-onboard").hidden = !empty;
    $("#f-main").hidden = offline || empty;
    if (offline) { $("#f-offline-msg").textContent = o?.error || "Checking…"; return; }
    if (empty) return;
    renderHeader();
    if (!F.project) renderOverview();
  }

  function renderHeader() {
    const o = F.overview;
    const p = project();
    const sync = `<button class="btn btn-secondary btn-sm" data-f="sync" title="Check the tracker and start agents now instead of waiting for the next minute">${IC.sync}Sync now</button>`;
    if (!p) {
      $("#f-title").textContent = "All projects";
      paint($("#f-meta"), `
        <span class="status-pill ${o.paused ? "paused" : o.working.length ? "running" : "idle"}"><span class="dot"></span>${o.paused ? "Paused" : o.working.length ? "Working" : "Idle"}</span>
        <span>${plural(o.projects.length, "project")}</span><span class="meta-sep">·</span>
        <span>${plural(o.working.length, "agent")} at work</span><span class="meta-sep">·</span>
        <button class="meta-link" data-f="dashboard">CloudWatch dashboard</button>`, "meta");
      paint($("#f-tabs"), `
        <span class="spacer"></span>
        <div class="f-actions">
          ${sync}
          <button class="btn btn-secondary btn-sm" data-f="pause-all">${o.paused ? `${IC.play}Resume factory` : `${IC.pause}Pause factory`}</button>
        </div>`, "tabs");
      return;
    }
    const paused = p.paused || o.paused;
    $("#f-title").textContent = p.id;
    paint($("#f-meta"), `
      <span class="status-pill ${paused ? "paused" : p.busy ? "running" : "idle"}" title="${paused ? "Agents already working will finish; no new ones start." : p.busy ? "" : "Agents start within a minute of an issue being queued."}"><span class="dot"></span>${o.paused ? "Factory paused" : p.paused ? "Paused" : p.busy ? "Working" : "Idle"}</span>
      <button class="meta-link" data-f="open-repo">${esc(repoShort(p.repo_url))}</button>
      <span class="meta-sep">·</span>
      <span class="tag-chip">${esc(TRACKER_LABEL[p.tracker_type] || p.tracker_type)} · label “${esc(p.trigger_label)}”</span>
      <span class="meta-sep">·</span>${slotsHtml(p)}`, "meta");
    const tab = (key, label, n) => `<button role="tab" class="tab" data-ftab="${key}" aria-selected="${F.tab === key}">${label} <kbd>⌘${n}</kbd></button>`;
    paint($("#f-tabs"), `
      ${tab("board", "Board", 1)}${tab("activity", "Activity", 2)}${tab("assistant", "Assistant", 3)}${tab("settings", "Settings", 4)}
      <span class="spacer"></span>
      <div class="f-actions">
        ${sync}
        <button class="btn btn-secondary btn-sm" data-f="pause-project" title="${p.paused ? "Let agents start on this project again" : "Stop new agents starting on this project. Ones already working finish."}">${p.paused ? `${IC.play}Resume` : `${IC.pause}Pause`}</button>
      </div>`, "tabs");
  }

  // ---------------------------------------------------------------- overview
  function renderOverview() {
    const o = F.overview;
    const stat = (n, label, cls = "") => `<div class="f-stat ${n ? cls : ""}"><b>${n}</b><span>${label}</span></div>`;
    const card = (p) => `
      <button class="f-project" data-project="${esc(p.id)}">
        <div class="f-project-head">
          <span class="dot ${p.paused || o.paused ? "paused" : p.busy ? "running" : "idle"}"></span>
          <strong>${esc(p.id)}</strong><span class="spacer"></span>${slotsHtml(p)}
        </div>
        <div class="f-project-repo">${esc(repoShort(p.repo_url))} · ${esc(TRACKER_LABEL[p.tracker_type] || p.tracker_type)}${p.paused ? " · paused" : ""}</div>
        <div class="f-stats">
          ${stat(p.counts.READY, "Queued")}
          ${stat(p.counts.CLAIMED + p.counts.RUNNING, "Working", "hot")}
          ${stat(p.counts.IN_REVIEW, "Review")}
          ${stat(p.counts.FAILED, "Failed", "bad")}
        </div>
      </button>`;
    const work = (i) => `
      <button class="f-work-row" data-item="${esc(i.item_id)}" data-project="${esc(i.project)}">
        <span class="tag-chip">${esc(i.project)}</span>
        <span class="f-id">${esc(ref(i.item_id))}</span>
        <span class="t">${esc(i.title || "")}</span>
        <span class="p">${esc(PHASE_LABEL[i.phase] || (i.status === "CLAIMED" ? "Starting sandbox" : i.phase || ""))}</span>
        <span class="a">${timeAgo(i.claimed_at)}</span>
      </button>`;
    paint($("#f-body"), `
      <div class="f-overview">
        <section>
          <h3 class="f-section-title">Projects</h3>
          <div class="f-projects">${o.projects.map(card).join("")}</div>
        </section>
        <section>
          <h3 class="f-section-title">Agents at work</h3>
          ${o.working.length ? `<div class="f-work">${o.working.map(work).join("")}</div>`
            : `<div class="f-quiet">${o.paused ? "The factory is paused, so no new agents start." : "No agents are working right now. They start within a minute of an issue getting its label."}</div>`}
        </section>
      </div>`, "body");
  }

  // ---------------------------------------------------------------- board
  function cardHtml(i, fresh) {
    const working = i.status === "CLAIMED" || i.status === "RUNNING";
    const chips = [];
    if (working) {
      chips.push(`<span class="f-chip live"><span class="dot running"></span>${esc(PHASE_LABEL[i.phase] || "Starting sandbox")}</span>`);
      if (i.attempts > 1) chips.push(`<span class="f-chip warn">attempt ${i.attempts}</span>`);
    }
    if (i.status === "READY") {
      if (i.blocked_by.length) chips.push(`<span class="f-chip warn" title="Starts when these merge">${IC.lock}waiting on ${i.blocked_by.map(ref).map(esc).join(", ")}</span>`);
      else if (i.rework_count && !i.conflicted) chips.push(`<span class="f-chip">rework ${i.rework_count}</span>`);
      else if (i.attempts) chips.push(`<span class="f-chip warn">retrying</span>`);
    }
    if (i.pr_number && i.status !== "READY") chips.push(`<span class="f-chip pr">${ICONS.pr}PR #${i.pr_number}</span>`);
    if (i.awaiting_approval) chips.push(`<span class="f-chip todo" title="Read the diff, then open the pull request">${IC.eye}review the diff</span>`);
    if (i.conflicted) chips.push(`<span class="f-chip warn" title="Its pull request no longer merges cleanly">${working || i.status === "READY" ? "resolving conflict" : "merge conflict"}</span>`);
    if (i.status === "IN_REVIEW" && i.rework_exhausted) chips.push(`<span class="f-chip warn">rework limit reached</span>`);
    if (i.status === "PLANNED") chips.push(`<span class="f-chip">${plural(i.plan_issues.length, "sub-task")}</span>`);
    if (i.status === "CANCELLED") chips.push(`<span class="f-chip">cancelled</span>`);
    if (i.status === "DONE") chips.push(`<span class="f-chip ok">${ICONS.check}merged</span>`);
    let pipe = "";
    if (working) {
      const steps = i.kind === "prd" ? PRD_STEPS : TASK_STEPS;
      const at = stepIndex(i);
      pipe = `<div class="f-pipe">${steps.map((_, n) => `<i class="${n < at ? "done" : n === at ? "now" : ""}"></i>`).join("")}</div>`;
    }
    const when = working ? i.claimed_at : i.updated_at || i.created_at;
    return `
      <button class="f-card${i.item_id === F.item ? " active" : ""}${i.status === "CANCELLED" ? " dim" : ""}${fresh ? " enter" : ""}" data-item="${esc(i.item_id)}">
        <div class="f-card-top"><span class="f-id">${esc(ref(i.item_id))}</span>${i.kind === "prd" ? '<span class="f-kind">PRD</span>' : ""}<span class="spacer"></span><span>${timeAgo(when)}</span></div>
        <div class="f-card-title">${esc(i.title || "(untitled)")}</div>
        ${i.status === "FAILED" && i.error ? `<div class="f-card-err">${esc(firstLine(i.error))}</div>` : ""}
        ${chips.length ? `<div class="f-card-foot">${chips.join("")}</div>` : ""}
        ${pipe}
      </button>`;
  }

  function renderBoard() {
    const b = F.board;
    const p = project();
    const shell = $("#f-body");
    if (!$("#f-board", shell)) {   // built once per visit, so typing in the box survives board refreshes
      shell.innerHTML = `
        <form class="f-describe" id="f-describe" autocomplete="off">
          <textarea id="f-describe-input" rows="1" placeholder="Describe what you want built or fixed, in your own words…"></textarea>
          <button type="button" class="btn btn-ghost btn-sm" data-f="new-issue" title="Skip the draft and fill in the title and description yourself">Write it myself</button>
          <button type="submit" class="btn btn-primary btn-sm" id="f-describe-go" title="A model in your AWS account drafts the issue for you to check before it's filed">Draft issue <kbd>⌘N</kbd></button>
        </form>
        <div id="f-board" class="f-board"></div>`;
      F.sig.body = "board-shell";
      delete F.sig.board;
      const input = $("#f-describe-input");
      input.value = F.describe[F.project] || "";
      input.addEventListener("input", () => { F.describe[F.project] = input.value; window.CA.autosize(input); });
      input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); describeTask(); } });
      $("#f-describe").addEventListener("submit", (e) => { e.preventDefault(); describeTask(); });
      window.CA.autosize(input);
    }
    const body = $("#f-board");
    if (!b) { paint(body, `<div class="loading"><span class="spinner"></span>Loading the board…</div>`, "board"); return; }
    const known = F.boardKnown || new Set();
    const first = !F.boardKnown;
    const order = { CLAIMED: 0, RUNNING: 0 };
    // A cancelled item whose issue is back in the Backlog column is shown there, not twice.
    const inBacklog = new Set(F.backlog?.supported ? F.backlog.issues.map((i) => i.id) : []);
    const cols = backlogColumnHtml() + COLUMNS.map((c) => {
      let items = b.items.filter((i) => c.statuses.includes(i.status) && !(i.status === "CANCELLED" && (inBacklog.has(i.item_id) || p.tracker_type === "github")));
      if (c.optional && !items.length) return "";
      if (c.key === "queued") items.sort((x, y) => (x.blocked_by.length - y.blocked_by.length) || (x.priority ?? 5) - (y.priority ?? 5) || (x.created_at || 0) - (y.created_at || 0));
      else if (c.key === "working") items.sort((x, y) => (order[x.status] - order[y.status]) || (x.claimed_at || 0) - (y.claimed_at || 0));
      else items.sort((x, y) => (y.updated_at || 0) - (x.updated_at || 0));
      const more = c.key === "done" && b.hidden_done ? `<div class="col-empty">+ ${b.hidden_done} older</div>` : "";
      return `
        <section class="col c-${c.key}">
          <div class="col-head"><span class="mark"></span>${c.title}<span class="n">${items.length}</span></div>
          <div class="col-body">${items.map((i) => cardHtml(i, !first && !known.has(`${i.item_id}:${c.key}`))).join("") || `<div class="col-empty">${c.empty}</div>`}${more}</div>
        </section>`;
    }).join("");
    // Keep each column's scroll position across a re-render.
    const scroll = $$(".col", body).map((c) => [c.className, $(".col-body", c).scrollTop]);
    const left = $(".board", body)?.scrollLeft || 0;
    if (paint(body, `<div class="board">${cols}</div>`, "board")) {
      for (const [cls, top] of scroll) { const col = $$(".col", body).find((c) => c.className === cls); if (col) $(".col-body", col).scrollTop = top; }
      $(".board", body).scrollLeft = left;
    }
    F.boardKnown = new Set(b.items.map((i) => `${i.item_id}:${COLUMNS.find((c) => c.statuses.includes(i.status))?.key}`));
  }

  // ---------------------------------------------------------------- backlog
  // Open issues in the tracker that nobody has handed to the agents yet. They are the
  // board's first column, so the whole life of an issue reads left to right.
  function backlogColumnHtml() {
    const b = F.backlog;
    const p = project();
    if (!b || !b.supported || !p) return "";   // Jira and Linear keep their backlog in the tracker
    const card = (i) => `
      <button class="f-card f-card-backlog${i.id === F.backlogItem ? " active" : ""}" data-backlog-card="${esc(i.id)}">
        <div class="f-card-top"><span class="f-id">${esc(ref(i.id))}</span>${i.prd ? '<span class="f-kind">PRD</span>' : ""}</div>
        <div class="f-card-title">${esc(i.title || "(untitled)")}</div>
        <div class="f-card-foot"><span class="f-hand" data-backlog="hand" data-id="${esc(i.id)}" title="${i.prd ? "A planning agent breaks it into sub-tasks" : "Queue it for an agent now"}">${i.prd ? "Plan it" : "Hand to agents"}</span></div>
      </button>`;
    const empty = b.error ? `Couldn't read the tracker: ${esc(b.error)}`
      : `Issues not yet handed to the agents wait here: ones you save for later, or open on GitHub without the “${esc(p.trigger_label)}” label.`;
    return `
      <section class="col c-backlog">
        <div class="col-head"><span class="mark"></span>Backlog<span class="n">${b.issues.length}</span></div>
        <div class="col-body">${b.issues.map(card).join("") || `<div class="col-empty">${empty}</div>`}</div>
      </section>`;
  }

  function openBacklogIssue(id) {
    closeDrawer();
    F.backlogItem = String(id);
    $("#f-drawer").hidden = false;
    $("#view-factory").classList.add("has-drawer");
    $$(".f-card").forEach((c) => c.classList.toggle("active", c.dataset.backlogCard === F.backlogItem));
    renderBacklogDrawer();
  }

  function renderBacklogDrawer() {
    const i = F.backlog?.issues.find((x) => x.id === F.backlogItem);
    if (!i) return void closeDrawer();   // handed over, closed or labelled elsewhere
    const p = project();
    const btn = (action, label, cls, title = "") => `<button class="btn ${cls} btn-sm" data-backlog="${action}" data-id="${esc(i.id)}" title="${title}">${label}</button>`;
    paint($("#f-drawer"), `
      <div class="dr-head">
        <div class="dr-top">
          <button class="f-id dr-ref" data-backlog="open" data-id="${esc(i.id)}" title="Open the issue in ${esc(TRACKER_LABEL[p.tracker_type] || p.tracker_type)}">${esc(p.id)} · ${esc(ref(i.id))}${IC.link}</button>${i.prd ? '<span class="f-kind">PRD</span>' : ""}
          <span class="status-pill">Backlog</span>
          <span class="spacer"></span>
          <button class="btn btn-icon" data-item-action="close" aria-label="Close">${IC.close}</button>
        </div>
        <h3>${esc(i.title || "(untitled)")}</h3>
        <div class="dr-actions">
          ${btn("hand", i.prd ? "Plan it" : "Hand to agents", "btn-primary", i.prd ? "A planning agent breaks it into sub-tasks" : "One agent takes it from here to a pull request")}
          ${i.prd ? "" : btn("prd", "Plan as PRD", "btn-secondary", "Have a planning agent break this into sub-tasks instead")}
          <span class="spacer"></span><button class="dr-quiet" data-backlog="close" data-id="${esc(i.id)}" title="Close the issue on GitHub as not planned">Close issue</button>
        </div>
      </div>
      <div class="dr-main"><div class="dr-body">
        <div class="dr-note">Not handed to the agents yet. Nothing happens to it until you hand it over${p.tracker_type === "github" ? ` or add the “${esc(p.trigger_label)}” label on GitHub` : ""}.</div>
        ${i.labels.length ? `<dl class="dr-facts"><dt>Labels</dt><dd>${i.labels.map((l) => `<span class="tag-chip">${esc(l)}</span>`).join(" ")}</dd></dl>` : ""}
        <section class="dr-section"><h5>Description</h5><div class="dr-desc">${i.excerpt ? `${esc(i.excerpt)}${i.excerpt.length >= 220 ? "…" : ""}` : '<span class="muted">No description.</span>'}</div></section>
      </div></div>`, "drawer");
  }

  async function backlogAction(action, id) {
    const issue = F.backlog?.issues.find((i) => i.id === id);
    if (!issue) return;
    if (action === "open") return void api().open_url(issue.url);
    if (action === "close") return void closeIssue(F.project, id, issue.title, null);
    const prd = action === "prd";
    await act(`hand:${id}`, async () => {
      await call("factory_hand_off", F.project, id, prd);
      toast(prd || issue.prd ? `${ref(id)} is queued for planning` : `${ref(id)} handed to the agents`, "success");
      F.backlog.issues = F.backlog.issues.filter((i) => i.id !== id);
      if (F.backlogItem === id) closeDrawer();
      renderBoard();
      await loadBoard();
      loadOverview();
    });
  }

  // ---------------------------------------------------------------- activity
  function eventIcon(e) {
    const checks = e.data?.checks;
    if (e.kind === "checks" || e.kind === "baseline") {
      const failed = checks?.some((c) => !c.passed && c.exit_code !== 127);
      return e.kind === "checks" ? (failed ? ["bad", ICONS.x] : ["ok", ICONS.check]) : ["", ICONS.terminal];
    }
    return {
      queued: ["", IC.clock], claimed: ["live", IC.play], phase: ["live", IC.dot], context: ["", ICONS.file],
      review: [/^request_changes/.test(e.message) ? "bad" : "ok", IC.eye], published: ["ok", ICONS.pr], planned: ["ok", ICONS.check],
related: ["", ICONS.folder], ready: ["ok", IC.eye], conflict: ["bad", ICONS.alert], approved: ["ok", ICONS.check], done: ["ok", ICONS.check], failed: ["bad", ICONS.alert], reaped: ["bad", ICONS.alert],
      start_failed: ["bad", ICONS.alert], cancelled: ["", ICONS.x], rework: ["", ICONS.pencil], artifacts: ["", ICONS.folder],
    }[e.kind] || ["", IC.dot];
  }

  function renderActivity() {
    const body = $("#f-body");
    if (!F.activity) { paint(body, `<div class="loading"><span class="spinner"></span>Loading activity…</div>`, "body"); return; }
    const feed = F.activity.filter((e) => e.kind !== "artifacts");
    if (!feed.length) {
      paint(body, `<div class="empty-state">${IC.clock}<h4>Nothing has happened yet</h4><p>Every step an agent takes on this project's items is recorded here.</p></div>`, "body");
      return;
    }
    paint(body, `<div class="f-feed">${feed.map((e) => {
      const [cls, icon] = eventIcon(e);
      return `
        <button class="f-feed-row" data-item="${esc(e.item_id)}">
          <span class="when">${timeAgo(e.at)}</span>
          <span class="ev-icon ${cls}">${icon}</span>
          <span class="what"><b>${esc(ref(e.item_id))} ${esc(e.title)}</b><span>${esc(e.message)}</span></span>
        </button>`;
    }).join("")}</div>`, "body");
  }

  // ---------------------------------------------------------------- project form
  function projectFormHtml(p, isNew) {
    const d = F.overview?.defaults || {};
    const v = (key, fallback = "") => esc(p?.[key] ?? fallback);
    const t = p?.tracker || {};
    const type = isNew ? F.trackerType : (p?.tracker_type || "github");
    const seg = ["github", "jira", "linear"].map((k) =>
      `<button type="button" role="radio" data-tracker="${k}" aria-checked="${k === type}">${TRACKER_LABEL[k]}</button>`).join("");
    const trackerFields = {
      github: `<label class="field wide"><span>Issues repo <em>(only if issues live in a different repo than the code)</em></span>
        <input name="tracker_repo" placeholder="owner/name" value="${esc(t.repo || "")}" spellcheck="false"></label>`,
      jira: `<label class="field"><span>Jira site</span><input name="jira_url" placeholder="https://acme.atlassian.net" value="${esc(t.base_url || "")}" spellcheck="false"></label>
        <label class="field"><span>Project key</span><input name="jira_project" placeholder="ENG" value="${esc(t.project_key || "")}" spellcheck="false"></label>
        <label class="field wide"><span>Credentials secret</span><input name="tracker_secret" class="code" placeholder="cloudagent/trackers/jira" value="${esc(t.secret_id || "")}" spellcheck="false">
          <small>A Secrets Manager secret holding <code>{"email": "...", "token": "..."}</code>. Name it <code>cloudagent/trackers/…</code></small></label>`,
      linear: `<label class="field"><span>Team key</span><input name="linear_team" placeholder="ENG" value="${esc(t.team_key || "")}" spellcheck="false"></label>
        <label class="field"><span>Credentials secret</span><input name="tracker_secret" class="code" placeholder="cloudagent/trackers/linear" value="${esc(t.secret_id || "")}" spellcheck="false">
          <small>Holds <code>{"token": "lin_api_..."}</code>.</small></label>`,
    }[type];
    const toggle = (name, on, title, text) => `
      <label class="f-toggle"><input type="checkbox" name="${name}" ${on ? "checked" : ""}><div><b>${title}</b><span>${text}</span></div></label>`;
    const num = (name, label, hint) => `
      <label class="field"><span>${label}</span><input name="${name}" type="number" value="${v(name, d[name])}"><small>${hint}</small></label>`;
    return `
      <div class="f-grid">
        <label class="field"><span>Name</span><input name="id" placeholder="web" value="${v("id")}" ${isNew ? "required" : "disabled"} spellcheck="false"></label>
        <label class="field"><span>Base branch</span><input name="base_branch" value="${v("base_branch", d.base_branch || "main")}" spellcheck="false"></label>
        ${isNew ? `<div class="field wide"><span>Repository</span><div class="seg" role="radiogroup">
          <button type="button" role="radio" data-repo-mode="existing" aria-checked="${F.repoMode === "existing"}">Use an existing repo</button>
          <button type="button" role="radio" data-repo-mode="new" aria-checked="${F.repoMode === "new"}">Create a new repo</button></div></div>` : ""}
        ${isNew && F.repoMode === "new" ? `
          <label class="field"><span>Owner</span><select name="repo_owner">${F.owners
            ? [F.owners.user, ...F.owners.orgs].map((o) => `<option>${esc(o)}</option>`).join("") : "<option value=\"\">Loading…</option>"}</select></label>
          <label class="field"><span>Repository name</span><input name="repo_name" placeholder="my-new-app" required spellcheck="false"></label>
          <label class="field wide"><span>Description <em>(optional)</em></span><input name="repo_description" placeholder="What this project is"></label>
          <div class="wide f-toggles">${toggle("repo_private", true, "Private repository", "Created on GitHub with a first commit, so agents have a branch to start from.")}</div>`
          : `<label class="field wide"><span>${isNew ? "Repository URL" : "Repository"}</span><input name="repo_url" placeholder="https://github.com/owner/repo" value="${v("repo_url")}" required spellcheck="false"></label>`}
      </div>
      <div class="field"><span>Issues come from</span><div class="seg" data-role="tracker-seg" role="radiogroup">${seg}</div></div>
      <div class="f-grid">${trackerFields}</div>
      <div class="f-grid">
        <label class="field"><span>Trigger label</span><input name="trigger_label" value="${v("trigger_label", d.trigger_label || "factory")}" spellcheck="false">
          <small>Only issues with this label go to agents.</small></label>
        ${num("max_agents", "Agents at once", "Sandboxes working this project in parallel.")}
      </div>
      ${isNew ? "" : `<div class="field wide f-related-field"><span>Related repositories <em>(agents read these for context; they can't change them)</em></span><div id="f-related"></div></div>`}
      <div class="f-toggles">
        ${toggle("review", p ? p.review : true, "Reviewer agent", "A second agent reviews each diff before the pull request opens.")}
        ${toggle("approve_before_pr", p?.approve_before_pr, "Ask me before opening pull requests", "Finished work waits in In review. You read the diff and open the pull request, or send it back.")}
        ${toggle("resolve_conflicts", p ? p.resolve_conflicts : true, "Resolve merge conflicts automatically", "When a pull request stops merging cleanly, an agent merges the base branch in and re-runs the checks.")}
        ${toggle("auto_approve_plans", p?.auto_approve_plans, "Start planned sub-tasks automatically", "Otherwise sub-tasks from a PRD wait for you to approve the plan.")}
        ${isNew ? toggle("webhook", true, "Create the GitHub webhook", "So the factory hears about reviews, CI failures and merges right away. Needs webhook admin rights on the token.") : ""}
      </div>
      <details class="f-more">
        <summary>Checks, model and limits</summary>
        <div class="f-grid">
          <label class="field wide"><span>Checks <em>(one per line, name=command; leave empty to detect from the repo)</em></span>
            <textarea name="checks" class="code" rows="3" placeholder="lint=npm run lint&#10;test=npm test" spellcheck="false">${esc((p?.checks || []).map((c) => `${c.name}=${c.command}`).join("\n"))}</textarea></label>
          <label class="field wide"><span>Setup commands <em>(run before the checks)</em></span>
            <textarea name="setup" class="code" rows="2" placeholder="npm ci" spellcheck="false">${esc((p?.setup || []).join("\n"))}</textarea></label>
          <label class="field wide"><span>Model <em>(Bedrock model id; empty uses the runtime's default)</em></span>
            <input name="model_id" class="code" value="${v("model_id")}" spellcheck="false"></label>
          ${num("max_attempts", "Attempts", "Fresh sandboxes tried before an item fails.")}
          ${num("max_fix_iterations", "Fix rounds", "Check-and-fix loops inside one sandbox.")}
          ${num("max_review_rounds", "Review rounds", "Reviewer-and-fix loops.")}
          ${num("max_rework_rounds", "Rework rounds", "Times a PR is reworked after review or CI.")}
          ${num("max_tokens", "Token budget", "Model tokens per attempt.")}
        </div>
      </details>
      <input type="hidden" name="tracker_type" value="${type}">
      ${isNew ? `<input type="hidden" name="repo_mode" value="${F.repoMode}">` : ""}
      <div class="modal-actions">
        <span class="spacer"></span>
        ${isNew ? '<button type="button" class="btn btn-ghost" data-close>Cancel</button>' : ""}
        <button type="submit" class="btn btn-primary">${!isNew ? "Save changes" : F.repoMode === "new" ? "Create repo and connect" : "Connect project"}</button>
      </div>`;
  }

  function readForm(form) {
    const data = {};
    for (const el of form.elements) {
      if (!el.name) continue;
      data[el.name] = el.type === "checkbox" ? el.checked : el.value;
    }
    return data;
  }

  function openConnect() {
    if (!F.overview?.connected) return;
    F.trackerType = "github";
    F.repoMode = "existing";
    const form = $("#f-project-form");
    delete form.dataset.named;
    form.innerHTML = projectFormHtml(null, true);
    openModal("#f-project-modal");
  }

  /** Re-render a project form (tracker or repo mode changed), keeping what was typed. */
  function rerenderForm(form) {
    const typed = readForm(form);
    const isNew = form.dataset.new === "1";
    form.innerHTML = projectFormHtml(isNew ? null : project(), isNew);
    for (const [name, value] of Object.entries(typed)) {
      const el = form.elements[name];
      if (!el || name === "tracker_type" || name === "repo_mode") continue;
      if (el.type === "checkbox") el.checked = value; else if (value) el.value = value;
    }
  }

  async function setRepoMode(form, mode) {
    F.repoMode = mode;
    rerenderForm(form);
    if (mode !== "new") return;
    form.elements.repo_name?.focus();
    if (F.owners) return;
    try { F.owners = await call("factory_github_owners"); } catch { F.repoMode = "existing"; }
    if (!$("#f-project-modal").hidden) rerenderForm(form);
  }

  function switchTracker(form, type) {
    if (form.dataset.new === "1") { F.trackerType = type; rerenderForm(form); return; }
    const typed = readForm(form);
    form.innerHTML = projectFormHtml({ ...project(), tracker_type: type }, false);
    for (const [name, value] of Object.entries(typed)) {
      const el = form.elements[name];
      if (!el || name === "tracker_type") continue;
      if (el.type === "checkbox") el.checked = value; else el.value = value;
    }
  }

  async function submitProject(form) {
    const isNew = form.dataset.new === "1";
    const data = { ...readForm(form), new: isNew };
    if (!isNew) { data.id = F.project; data.related_repos = F.related.list.map((r) => ({ url: r.url, note: r.note || "" })); }
    const button = $('button[type="submit"]', form);
    button.disabled = true;
    try {
      const result = await call("factory_save_project", data);
      const id = result.project.id;
      if (isNew) {
        closeModals();
        if (result.repo_created) toast(`Created ${result.repo_created.full_name} on GitHub`, "success");
        toast(result.tracker_error ? `Connected ${id}, but the tracker didn't answer: ${result.tracker_error}`
          : `Connected ${id}. ${plural(result.waiting, "labelled issue")} waiting.`, result.tracker_error ? "error" : "success");
        if (result.webhook?.ok) toast(result.webhook.existing ? "The GitHub webhook was already there." : "GitHub webhook created.", "success");
        else if (result.webhook) toast(`Couldn't create the webhook: ${result.webhook.error}. Set it up from Settings.`, "error");
        world?.celebrate();
        await loadOverview();
        selectProject(id);
      } else {
        toast("Saved", "success");
        await loadOverview();
      }
    } catch { /* shown by call() */ } finally { button.disabled = false; }
  }

  // ---------------------------------------------------------------- settings
  async function renderSettings() {
    const p = project();
    const body = $("#f-body");
    if (!p) return;
    let hook = F.hook?.id === p.id ? F.hook : null;
    if (!hook) {
      try { hook = { id: p.id, ...(await api().factory_webhook_info(p.id)) }; F.hook = hook; } catch { hook = { id: p.id, url: "", events: [], secret_id: "" }; }
      if (F.project !== p.id || F.tab !== "settings") return;
    }
    const html = `
      <div class="f-settings">
        <div class="f-panel">
          <h4>Project</h4>
          <p>How agents work <b>${esc(repoShort(p.repo_url))}</b> and where their tasks come from.</p>
          <form class="f-form" id="f-settings-form" data-new="0" autocomplete="off">${projectFormHtml(p, false)}</form>
        </div>
        <div class="f-panel">
          <h4>Webhook</h4>
          <p>Without a webhook the factory still polls for labelled issues, but it won't hear about reviews, CI failures or merges.</p>
          <dl class="f-kv">
            <dt>Payload URL</dt><dd title="${esc(hook.url)}">${esc(hook.url)}</dd><button class="btn btn-ghost btn-sm" data-f="copy-hook-url">Copy</button>
            <dt>Content type</dt><dd>application/json</dd><span></span>
            <dt>Secret</dt><dd>stored in Secrets Manager</dd><button class="btn btn-ghost btn-sm" data-f="copy-hook-secret">Copy</button>
            <dt>Events</dt><dd title="${esc(hook.events.join(", "))}">${esc(hook.events.join(", "))}</dd><span></span>
          </dl>
          <div class="f-row-actions">
            <button class="btn btn-secondary btn-sm" data-f="create-hook">Create it on GitHub for me</button>
            <button class="btn btn-ghost btn-sm" data-f="open-hooks">Open the repo's webhook settings</button>
          </div>
        </div>
        <div class="f-panel danger">
          <h4>Remove project</h4>
          <p>Agents stop being started for it. Its issues, branches and pull requests are left alone, and its history stays in the table.</p>
          <button class="btn btn-danger btn-sm" data-f="remove-project">Remove ${esc(p.id)}</button>
        </div>
      </div>`;
    // Don't repaint a form someone is typing in.
    if (F.sig.body !== undefined && $("#f-settings-form") && F.settingsFor === p.id) return;
    F.settingsFor = p.id;
    paint(body, html, "body");
    F.related = { for: p.id, list: (p.related_repos || []).map((r) => ({ ...r })), candidates: null, suggested: [], error: "" };
    renderRelated();
    loadRelated(p.id);
  }

  // ---- related repositories: siblings the agents can read (the API a client calls, a shared schema)
  const repoName = (url) => repoShort(url);

  async function loadRelated(pid) {
    try {
      const r = await api().factory_related_repos(pid);
      if (F.related.for !== pid) return;
      F.related.candidates = r.candidates; F.related.suggested = r.suggested;
    } catch (e) {
      if (F.related.for !== pid) return;
      F.related.candidates = []; F.related.error = errMsg(e);
    }
    renderRelated();
  }

  function renderRelated() {
    const el = $("#f-related");
    if (!el) return;
    const R = F.related;
    const have = new Set(R.list.map((r) => r.url.toLowerCase()));
    const rows = R.list.map((r, n) => `
      <div class="rel-row">
        <span class="rel-name" title="${esc(r.url)}">${ICONS.folder}${esc(repoName(r.url))}</span>
        <input class="rel-note" data-related-note="${n}" value="${esc(r.note || "")}" placeholder="What is it? e.g. the REST API this app calls" maxlength="300">
        <button type="button" class="btn btn-icon" data-related="remove" data-n="${n}" aria-label="Remove ${esc(repoName(r.url))}" title="Remove">${IC.close}</button>
      </div>`).join("");
    const suggested = R.suggested.filter((s) => !have.has(s.url.toLowerCase()));
    const options = (R.candidates || []).filter((c) => !have.has(c.url.toLowerCase()));
    el.innerHTML = `
      ${rows || '<div class="rel-empty">None yet. Add the other repositories this one works with, so agents can check what they expect.</div>'}
      ${suggested.length ? `<div class="rel-suggest"><span>Suggested</span>${suggested.map((s) =>
        `<button type="button" class="chip" data-related="suggest" data-url="${esc(s.url)}" title="${esc(s.reason)}${s.description ? ` · ${esc(s.description)}` : ""}">${IC.plus}${esc(s.name)} <em>${esc(s.reason)}</em></button>`).join("")}</div>` : ""}
      <div class="rel-add">
        <input id="f-related-input" list="f-related-options" placeholder="${R.candidates === null ? "Loading repositories…" : "owner/name"}" spellcheck="false" autocomplete="off">
        <datalist id="f-related-options">${options.map((c) => `<option value="${esc(c.name)}">${esc(c.description || (c.private ? "private" : ""))}</option>`).join("")}</datalist>
        <button type="button" class="btn btn-secondary btn-sm" data-related="add">${IC.plus}Add</button>
      </div>
      ${R.error ? `<small class="rel-error">Couldn't list repositories (${esc(R.error)}). You can still type owner/name.</small>` : ""}`;
  }

  function relatedAction(action, el) {
    const R = F.related;
    const pool = [...(R.candidates || []), ...R.suggested];
    const add = (text) => {
      text = (text || "").trim().replace(/\.git$/, "").replace(/\/$/, "");
      if (!text) return;
      const url = text.startsWith("https://") ? text : `https://github.com/${text}`;
      if (!/^https:\/\/github\.com\/[^/\s]+\/[^/\s]+$/.test(url)) return void toast("Type the repository as owner/name.", "error");
      if (R.list.some((r) => r.url.toLowerCase() === url.toLowerCase())) return;
      if (R.list.length >= 8) return void toast("A project can have at most 8 related repositories.", "error");
      const known = pool.find((c) => c.url.toLowerCase() === url.toLowerCase());
      R.list.push({ url: known?.url || url, note: known?.description || "" });   // GitHub's description is a good first note
    };
    if (action === "remove") R.list.splice(+el.dataset.n, 1);
    else if (action === "suggest") add(el.dataset.url);
    else if (action === "add") add($("#f-related-input").value);
    renderRelated();
    if (action === "add") $("#f-related-input")?.focus();
  }

  // ---------------------------------------------------------------- drawer
  function openItem(pid, id) {
    F.backlogItem = null;
    F.item = String(id);
    F.itemProject = pid;
    F.detail = null;
    F.openEvents = new Set();
    F.drawerTab = "details";
    window.Assistant?.hide();
    delete F.sig.drawerHead;
    $("#f-drawer").hidden = false;
    $("#view-factory").classList.add("has-drawer");   // the board narrows to make room
    paint($("#f-drawer"), `<div class="loading"><span class="spinner"></span>Loading…</div>`, "drawer");
    $$(".f-card").forEach((c) => c.classList.toggle("active", c.dataset.item === F.item));
    requestAnimationFrame(() => $(".f-card.active")?.scrollIntoView({ block: "nearest", inline: "nearest" }));
    loadItem();
  }

  function closeDrawer() {
    if (!F.item && $("#f-drawer").hidden) return false;
    F.item = F.itemProject = F.detail = F.backlogItem = null;
    $("#f-drawer").hidden = true;
    $("#f-drawer").innerHTML = "";     // the chat's elements must not linger: the Assistant tab reuses their ids
    if (F.drawerTab === "chat") window.Assistant?.hide();
    F.drawerTab = "details";
    $("#view-factory").classList.remove("has-drawer");
    delete F.sig.drawer;
    delete F.sig.drawerHead;
    $$(".f-card.active").forEach((c) => c.classList.remove("active"));
    return true;
  }

  function stepperHtml(i) {
    const steps = i.kind === "prd" ? PRD_STEPS : TASK_STEPS;
    const working = i.status === "CLAIMED" || i.status === "RUNNING";
    const finished = ["IN_REVIEW", "DONE", "PLANNED"].includes(i.status);
    const at = working ? stepIndex(i) : -1;
    return `<div class="stepper">${steps.map(([key, label], n) => {
      const held = i.awaiting_approval && n === steps.length - 1;   // everything but the pull request is done
      const cls = held ? "now" : finished || (working && n < at) ? "done" : working && n === at ? "now" : "";
      const text = working && n === at && i.phase === "fixing" && key === "verifying" ? "Fixing" : label;
      return `<div class="step ${cls}"><i>${cls === "done" ? ICONS.check : ""}</i>${text}</div>`;
    }).join("")}</div>`;
  }

  function eventDataHtml(e) {
    const d = e.data;
    if (!d) return "";
    const parts = [];
    if (Array.isArray(d.checks) && d.checks.length) {
      parts.push(`<table class="checks">${d.checks.map((c) => {
        const state = c.passed ? ["ok", "passed"] : c.exit_code === 127 ? ["skip", "not installed"] : c.timed_out ? ["bad", "timed out"] : ["bad", `exit ${c.exit_code}`];
        return `<tr><td><b>${esc(c.name)}</b></td><td class="${state[0]}">${state[1]}</td><td class="cmd">${esc(c.command)}</td><td>${Number(c.seconds || 0).toFixed(1)}s</td></tr>`;
      }).join("")}</table>`);
    }
    if (Array.isArray(d.findings) && d.findings.length) {
      parts.push(`<ul>${d.findings.map((f) => `<li><b>${esc(f.severity || "note")}</b> ${f.file ? `<code>${esc(f.file)}${f.line ? `:${esc(f.line)}` : ""}</code> ` : ""}${esc(f.comment)}</li>`).join("")}</ul>`);
    }
    if (Array.isArray(d.files) && d.files.length && e.kind === "context") parts.push(`<pre>${esc(d.files.join("\n"))}</pre>`);
    for (const key of ["feedback", "detail"]) if (d[key]) parts.push(`<pre>${esc(d[key])}</pre>`);
    return parts.join("");
  }

  function renderDrawer() {
    const i = F.detail;
    if (!i) return;
    const pid = F.itemProject;
    const working = i.status === "CLAIMED" || i.status === "RUNNING";
    const btn = (action, label, cls = "btn-secondary", icon = "") => `<button class="btn ${cls} btn-sm" data-item-action="${action}">${icon}${label}</button>`;
    const actions = [];
    const diff = i.artifacts.filter((a) => a.name === "diff.patch").sort((x, y) => Number(y.attempt) - Number(x.attempt))[0];   // the latest run's
    if (i.awaiting_approval) actions.push(btn("approve-pr", "Open pull request", "btn-primary", ICONS.pr));
    if (i.pr_url) actions.push(btn("open-pr", `Open PR #${i.pr_number}`, i.status === "IN_REVIEW" ? "btn-primary" : "btn-secondary", ICONS.pr));
    if (diff) actions.push(`<button class="btn ${i.awaiting_approval ? "btn-secondary" : "btn-ghost"} btn-sm" data-artifact="${esc(diff.key)}" title="What the agent changed, as of its last run">${ICONS.file}View diff</button>`);
    if (i.status === "IN_REVIEW" && !i.rework_exhausted) actions.push(btn("fix", "Request changes", "btn-secondary", ICONS.pencil));
    if (i.status === "FAILED" || i.status === "CANCELLED") actions.push(btn("retry", "Retry", "btn-primary", IC.sync));
    const unreleased = i.plan_detail.filter((s) => !s.status).length;
    if (i.status === "PLANNED" && unreleased) actions.push(btn("approve", `Approve plan (${unreleased})`, "btn-primary", ICONS.check));
    if (i.pr_number || i.awaiting_approval) actions.push(btn("ask", "Try it locally", "btn-secondary", ICONS.terminal));
    const github = project(pid)?.tracker_type === "github";
    const quiet = [];   // ways to drop the item sit beside the tabs, out of the way of the main actions
    if (["READY", "FAILED", "IN_REVIEW"].includes(i.status)) {
      quiet.push(`<button class="dr-quiet" data-item-action="cancel" title="Take it back from the agents. The issue stays open${github ? " and returns to the Backlog column" : ""}.">${github ? "Move to backlog" : "Cancel"}</button>`);
    }
    if (github && ["READY", "FAILED", "IN_REVIEW", "CANCELLED"].includes(i.status)) {
      quiet.push(`<button class="dr-quiet" data-item-action="close-issue" title="Close the issue on GitHub as not planned">Close issue</button>`);
    }

    const facts = [];
    if (working) facts.push(["Phase", esc(PHASE_LABEL[i.phase] || "Starting sandbox")]);
    if (i.attempts) facts.push(["Attempt", `${i.attempts}${working && i.claimed_at ? ` · started ${timeAgo(i.claimed_at)} ago`.replace("now ago", "just now") : ""}`]);
    if (i.branch) facts.push(["Branch", `<span class="branch">${esc(i.branch)}</span>`]);
    if (i.rework_count) facts.push(["Reworked", `${plural(i.rework_count, "time")}${i.rework_exhausted ? " (limit reached)" : ""}`]);
    const tokens = i.tokens && typeof i.tokens === "object" ? (i.tokens.input_tokens || 0) + (i.tokens.output_tokens || 0) : i.tokens;
    if (tokens) facts.push(["Tokens", fmtTokens(tokens)]);
    if (working && i.lock_expires) {
      const left = Math.round(i.lock_expires - Date.now() / 1000);
      facts.push(["Lock", `held by ${esc((i.lock_owner || "").slice(0, 18))}… · ${left > 0 ? `renews within ${left}s` : "expired, will be reassigned"}`]);
    }
    if (i.labels?.length) facts.push(["Labels", i.labels.map((l) => `<span class="tag-chip">${esc(l)}</span>`).join(" ")]);

    const linkRow = (s) => `
      <button class="dr-link" data-goto="${esc(s.item_id)}" ${s.status ? "" : "disabled"}>
        <span class="f-id">${esc(ref(s.item_id))}</span><span class="t">${esc(s.title || (s.status ? "" : "waiting for approval"))}</span>
        ${s.status ? `<span class="status-pill s-${s.status}">${STATUS_LABEL[s.status]}</span>` : '<span class="tag-chip">proposed</span>'}
      </button>`;

    const events = i.events.filter((e) => e.kind !== "artifacts");
    const timeline = events.map((e) => {
      const [cls, icon] = eventIcon(e);
      const data = eventDataHtml(e);
      const open = F.openEvents.has(e.key);
      return `
        <div class="tl">
          <span class="ev-icon ${cls}">${icon}</span>
          <span class="msg">${esc(e.message)}</span>
          <span class="when">${timeAgo(e.at)}</span>
          ${data ? `<div class="tl-more"><button class="tl-toggle" data-event="${esc(e.key)}">${open ? "Hide details" : "Show details"}</button>${open ? `<div class="tl-data">${data}</div>` : ""}</div>` : ""}
        </div>`;
    }).join("");

    const attempts = [...new Set(i.artifacts.map((a) => a.attempt))];
    const artifacts = attempts.map((n) => `
      <div class="art-group"><span>Attempt ${esc(n)}</span>
        ${i.artifacts.filter((a) => a.attempt === n).map((a) => `<button class="chip" data-artifact="${esc(a.key)}" title="${fmtBytes(a.size)}">${esc(a.name)}</button>`).join("")}
      </div>`).join("");

    const dtab = (key, label) => `<button role="tab" class="tab" data-drawer-tab="${key}" aria-selected="${F.drawerTab === key}">${label}</button>`;
    const head = `
      <div class="dr-head">
        <div class="dr-top">
          ${i.url ? `<button class="f-id dr-ref" data-item-action="open-issue" title="Open the issue in the tracker">${esc(pid)} · ${esc(ref(i.item_id))}${IC.link}</button>` : `<span class="f-id">${esc(pid)} · ${esc(ref(i.item_id))}</span>`}${i.kind === "prd" ? '<span class="f-kind">PRD</span>' : ""}
          <span class="status-pill s-${i.status}">${working ? '<span class="dot running"></span>' : ""}${STATUS_LABEL[i.status] || i.status}</span>
          <span class="spacer"></span>
          <button class="btn btn-icon" data-item-action="close" aria-label="Close">${IC.close}</button>
        </div>
        <h3>${esc(i.title || "(untitled)")}</h3>
        <div class="dr-actions">${actions.join("")}</div>
        <div class="dr-tabs" role="tablist">${dtab("details", "Details")}${dtab("chat", "Chat")}<span class="spacer"></span>${quiet.join("")}</div>
      </div>`;
    const html = `
      <div class="dr-body">
        ${i.status !== "CANCELLED" ? stepperHtml(i) : ""}
        ${i.status === "FAILED" && i.error ? `<div class="dr-note bad">${esc(i.error)}</div>` : ""}
        ${i.status === "READY" && i.blocked_by.length ? `<div class="dr-note warn">Waiting on ${i.blocked_by.map(ref).map(esc).join(", ")} to merge before an agent starts.</div>` : ""}
        ${i.status === "READY" && i.rework?.feedback ? `<div class="dr-note"><b>Queued for rework</b> (${esc(i.rework.source || "")}):<br>${esc(i.rework.feedback).slice(0, 600)}</div>` : ""}
        ${i.awaiting_approval ? `<div class="dr-note todo"><b>Ready for your review.</b> The agent finished and its checks passed. The changes are on the <span class="branch">${esc(i.branch || "")}</span> branch; no pull request exists yet. View the diff, then open the pull request or request changes.</div>` : ""}
        ${i.conflicted ? `<div class="dr-note warn">${conflictNote(i, project(pid))}</div>` : ""}
        ${i.status === "IN_REVIEW" && i.rework_exhausted ? `<div class="dr-note warn">The factory has reworked this pull request as many times as the project allows. A person should take it from here.</div>` : ""}
        ${facts.length ? `<dl class="dr-facts">${facts.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>` : ""}
        ${i.plan_detail.length ? `<section class="dr-section"><h5>Sub-tasks</h5><div class="dr-links">${i.plan_detail.map(linkRow).join("")}</div></section>` : ""}
        ${i.deps_detail.length ? `<section class="dr-section"><h5>Depends on</h5><div class="dr-links">${i.deps_detail.map((s) => linkRow({ ...s, status: s.status || "" })).join("")}</div></section>` : ""}
        ${i.body ? `<section class="dr-section"><h5>Description</h5><div class="dr-desc md">${window.renderMarkdown(i.body)}</div></section>` : ""}
        <section class="dr-section"><h5>History</h5><div class="timeline">${timeline || '<div class="muted">Nothing yet.</div>'}</div></section>
        ${artifacts ? `<section class="dr-section"><h5>Run artifacts</h5>${artifacts}</section>` : ""}
      </div>`;
    const el = $("#f-drawer");
    if (!$("#dr-head-slot", el)) {   // the head and the main area repaint separately, so the chat survives item refreshes
      el.innerHTML = '<div id="dr-head-slot"></div><div id="dr-main" class="dr-main"></div>';
      delete F.sig.drawerHead; delete F.sig.drawer;
    }
    paint($("#dr-head-slot"), head, "drawerHead");
    const main = $("#dr-main");
    if (F.drawerTab === "chat") {
      const key = `${pid}#${i.item_id}`;
      if (main.dataset.chat !== key) {
        main.dataset.chat = key;
        F.sig.drawer = "chat";
        window.Assistant?.show(pid, main, { item: i.item_id, suggestions: itemSuggestions(i) });
      }
      return;
    }
    delete main.dataset.chat;
    const top = $(".dr-body", main)?.scrollTop || 0;
    if (paint(main, html, "drawer")) { const body = $(".dr-body", main); if (body) body.scrollTop = top; }
  }

  function conflictNote(i, p) {
    const pr = i.pr_number ? `Pull request #${i.pr_number}` : "This pull request";
    if (i.status === "READY") return `<b>Merge conflict.</b> ${pr} no longer merges cleanly. It is queued for an agent to merge the base branch in and re-run the checks.`;
    if (i.status === "CLAIMED" || i.status === "RUNNING") return `<b>Merge conflict.</b> An agent is merging the base branch into this branch and resolving the conflicts.`;
    const why = i.rework_exhausted ? "The factory has reworked it as many times as the project allows."
      : p && !p.resolve_conflicts ? "Automatic conflict resolution is off for this project."
      : "An agent already tried and it still conflicts.";
    return `<b>Merge conflict.</b> ${pr} no longer merges cleanly. ${why} Ask in Chat to resolve it on your Mac, or fix it on GitHub.`;
  }

  /** Starting points for an item's chat, from where the item stands. */
  function itemSuggestions(i) {
    const list = [];
    if (i.awaiting_approval) list.push("Check out this item's branch and run it locally so I can try it", "Walk me through what the agent changed on this branch");
    if (i.pr_number) {
      list.push("Run this pull request locally so I can try it", "Walk me through what this pull request changed");
      if (i.status === "IN_REVIEW") list.push("This pull request has a merge conflict. Resolve it and push the fix");
    }
    if (i.status === "FAILED") list.push("Why did this fail, and what should I do about it?");
    if (!i.pr_number) list.push("What would it take to build this?", "Which parts of the code will this touch?");
    return list.slice(0, 4);
  }

  function setDrawerTab(tab) {
    if (F.drawerTab === tab) return;
    if (F.drawerTab === "chat") window.Assistant?.hide();
    F.drawerTab = tab;
    delete F.sig.drawer;
    renderDrawer();
  }

  async function itemAction(action) {
    const i = F.detail;
    const [pid, id] = [F.itemProject, F.item];
    if (action === "close") return void closeDrawer();
    if (!i) return;
    if (action === "open-pr") return void api().open_url(i.pr_url);
    if (action === "ask") {   // the item's own chat already knows which pull request this is
      window.Assistant?.prefill(pid, i.pr_number ? "Run this pull request locally so I can try it." : `Check out the ${i.branch} branch and run it locally so I can try it.`, id);
      return void setDrawerTab("chat");
    }
    if (action === "open-issue") return void api().open_url(i.url);
    if (action === "fix") { $("#f-fix-text").value = ""; openModal("#f-fix-modal"); setTimeout(() => $("#f-fix-text").focus(), 0); return; }
    if (action === "approve-pr") {
      await act(`pr:${id}`, async () => {
        const r = await call("factory_open_pr", pid, id);
        toast(`Opened pull request #${r.pr_number}`, "success");
        world?.celebrate();
      });
    } else if (action === "retry") {
      await act(`retry:${id}`, async () => { await call("factory_retry", pid, id); toast(`${ref(id)} is queued again`, "success"); });
    } else if (action === "approve") {
      await act(`approve:${id}`, async () => { const n = await call("factory_approve", pid, id); toast(`Released ${plural(n, "sub-task")} to the agents`, "success"); world?.celebrate(); });
    } else if (action === "close-issue") {
      return void closeIssue(pid, id, i.title, i.status === "IN_REVIEW" ? i.pr_number : null);
    } else if (action === "cancel") {
      const github = project(pid)?.tracker_type === "github";
      const ok = await confirmDialog({ title: github ? `Move ${ref(id)} back to the backlog?` : `Cancel ${ref(id)}?`, body: `The agents stop working on it. The issue stays open and goes back to the Backlog${i.pr_number ? ", and its pull request is left open" : ""}; hand it over again whenever you like.`, ok: github ? "Move to backlog" : "Cancel item", no: "Keep it" });
      if (!ok) return;
      await act(`cancel:${id}`, async () => { await call("factory_cancel", pid, id); toast(`${ref(id)} is back in the backlog`); closeDrawer(); await loadBacklog(true); });
    }
    refresh();
  }

  /** Drop an issue for good: closed on GitHub as not planned, gone from the board. */
  async function closeIssue(pid, id, title, prNumber) {
    const ok = await confirmDialog({
      title: `Close ${ref(id)}?`,
      body: `“${title || "(untitled)"}” is closed on GitHub as not planned and leaves the board. You can reopen it on GitHub.`,
      // (work waiting for approval has no pull request to close; its branch stays on GitHub)
      ok: "Close issue", no: "Keep it",
      option: prNumber ? { label: `Also close pull request #${prNumber} (its branch is kept)`, checked: true } : null,
    });
    if (!ok) return;
    const closePr = !!prNumber && $("#confirm-option").checked;
    await act(`close:${id}`, async () => {
      const r = await call("factory_close_issue", pid, id, closePr);
      if (r.pr_error) toast(`Closed ${ref(id)}, but pull request #${prNumber} couldn't be closed: ${r.pr_error}`, "error");
      else toast(`Closed ${ref(id)}${r.pr_closed ? ` and pull request #${prNumber}` : ""}`);
      closeDrawer();
      if (F.backlog) F.backlog.issues = F.backlog.issues.filter((x) => x.id !== id);
      renderBoard();
      await Promise.all([refresh(), loadBacklog(true)]);
    });
  }

  const FILE_STATUS = { A: "new file", D: "deleted", R: "renamed", M: "" };
  function diffFileHtml(f) {
    const rows = f.binary ? '<div class="diff-note">Binary file, not shown.</div>'
      : `<table class="diff-table">${f.rows.map((r) => r.t === "hunk"
        ? `<tr class="hunk"><td class="ln"></td><td class="ln"></td><td class="code">${esc(r.text)}</td></tr>`
        : `<tr class="${r.t}"><td class="ln">${r.n ?? ""}</td><td class="ln">${r.m ?? ""}</td><td class="code" data-sign="${r.t === "add" ? "+" : r.t === "del" ? "−" : " "}">${esc(r.text) || " "}</td></tr>`).join("")}</table>`;
    return `
      <div class="diff-file">
        <div class="diff-file-head">
          <span class="path" title="${esc(f.path)}">${esc(f.status === "R" ? `${f.oldPath} → ${f.path}` : f.path)}</span>
          ${FILE_STATUS[f.status] ? `<span class="tag-chip">${FILE_STATUS[f.status]}</span>` : ""}
          <span class="n-add">+${f.add}</span><span class="n-del">−${f.del}</span>
        </div>
        ${rows}
      </div>`;
  }

  async function openArtifact(key) {
    const name = key.split("/").pop();
    $("#f-artifact-title").textContent = name;
    $("#f-artifact-meta").textContent = "Loading…";
    $("#f-artifact-body").textContent = "";
    $("#f-artifact-body").hidden = false;
    $("#f-artifact-diff").hidden = true;
    $("#f-artifact-diff").innerHTML = "";
    $("#f-artifact-modal").hidden = false;
    let art;
    try { art = await call("factory_artifact", F.itemProject, F.item, key); } catch { $("#f-artifact-modal").hidden = true; return; }
    $("#f-artifact-meta").textContent = `${fmtBytes(art.size)}${art.truncated ? " · showing the first part" : ""}`;
    const body = $("#f-artifact-body");
    const files = /\.(patch|diff)$/.test(name) ? window.CA.parseDiff(art.text) : [];
    if (files.length) {   // a real diff view: one block per file, removed lines red, added lines green
      const add = files.reduce((n, f) => n + f.add, 0), del = files.reduce((n, f) => n + f.del, 0);
      $("#f-artifact-title").textContent = "Changes";
      $("#f-artifact-meta").innerHTML = `${plural(files.length, "file")} · <span class="n-add">+${add}</span> <span class="n-del">−${del}</span>${art.truncated ? " · showing the first part" : ""}`;
      body.hidden = true;
      const view = $("#f-artifact-diff");
      view.innerHTML = files.map(diffFileHtml).join("");
      view.hidden = false;
      view.scrollTop = 0;
    } else if (/\.(patch|diff)$/.test(name) && !art.text.trim()) body.textContent = "No changes.";
    else body.textContent = art.text;
    $("#f-artifact-copy").onclick = async () => { await copyText(art.text); toast("Copied"); };
  }

  // ---------------------------------------------------------------- actions
  function selectProject(id, tab = "board") {
    closeDrawer();
    F.project = id || null;
    F.tab = tab;
    F.board = F.activity = F.backlog = null;
    F.boardKnown = null;
    F.settingsFor = null;
    delete F.sig.body;
    renderSidebar();
    renderShell();
    if (F.project) setTab(tab);
  }

  function setTab(tab) {
    if (!F.project) return;
    F.tab = tab;
    F.settingsFor = null;
    delete F.sig.body;
    renderHeader();
    if (tab !== "assistant" && !(F.item && F.drawerTab === "chat")) window.Assistant?.hide();
    if (tab === "assistant") { closeDrawer(); window.Assistant?.show(F.project, $("#f-body")); }
    else if (tab === "board") { renderBoard(); loadBoard(); loadBacklog(); }
    else if (tab === "activity") { renderActivity(); loadActivity(); }
    else { closeDrawer(); renderSettings(); }
  }

  function openIssue(queue = true, draft = null) {
    const p = project();
    if (!p) return;
    // "Write it myself" with something already typed in the box: keep those words.
    const typed = draft ? "" : ($("#f-describe-input")?.value.trim() || "");
    $("#f-issue-queue").checked = queue;
    setIssueKind(draft?.kind || "task");
    $("#f-issue-name").value = draft?.title || "";
    $("#f-issue-body").value = draft?.body || typed;
    F.issueFromDescribe = !!draft || !!typed;
    const where = `${TRACKER_LABEL[p.tracker_type] || p.tracker_type} for ${p.id} (${repoShort(p.repo_url)})`;
    $("#f-issue-title").textContent = draft?.model_id ? "Check the draft" : "New issue";
    setTimeout(() => $("#f-issue-name").focus(), 0);
    $("#f-issue-lede").textContent = draft?.model_id
      ? `Drafted from your description by ${draft.model_id}. Edit anything, then file it to ${where}.`
      : `Written to ${where}. The factory reads it from there, so it's the same issue everywhere.`;
    openModal("#f-issue-modal");
  }

  /** The board's box: plain words in, an issue draft out, for the person to check and file. */
  async function describeTask() {
    const input = $("#f-describe-input");
    const text = input?.value.trim();
    if (!text || F.busy.has("describe")) return;
    const button = $("#f-describe-go");
    F.busy.add("describe");
    button.disabled = input.disabled = true;
    button.innerHTML = '<span class="spinner"></span>Drafting…';
    let draft;
    try { draft = await api().assistant_draft_issue(F.project, text); }
    catch (e) {
      // No model, no problem: the form still works, with their words as the description.
      toast(`Couldn't draft it (${errMsg(e)}). Write the title yourself.`, "error");
      draft = { title: "", body: text, kind: "task" };
    } finally {
      F.busy.delete("describe");
      if (button.isConnected) { button.disabled = input.disabled = false; button.innerHTML = "Draft issue <kbd>⌘N</kbd>"; }
    }
    openIssue(true, draft);
  }

  function setIssueKind(kind) {
    F.issueKind = kind;
    const p = project();
    $$("#f-issue-kind [data-kind]").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.kind === kind)));
    const prd = kind === "prd";
    $("#f-issue-body-label").textContent = prd ? "Requirements" : "Description";
    $("#f-issue-body").placeholder = prd
      ? "Describe the feature: who it's for, what it must do, and what's out of scope."
      : "What should change, and how will you know it works?";
    $("#f-issue-hint").textContent = prd
      ? `A planning agent breaks this into sub-tasks with dependencies. ${p?.auto_approve_plans ? "They start automatically." : "They wait for you to approve the plan."}`
      : "One agent takes it from here to a pull request.";
    const queue = $("#f-issue-queue").checked;
    $("#f-issue-queue-text").textContent = queue
      ? `Labelled “${p?.trigger_label}” right away; an agent starts within a minute.`
      : "Saved to the board's Backlog column. Hand it over from there when you're ready.";
    $("#f-issue-submit").textContent = !queue ? "Save to backlog" : prd ? "Plan this PRD" : "Hand to agents";
  }

  async function submitIssue(e) {
    e.preventDefault();
    const button = $("#f-issue-submit");
    button.disabled = true;
    try {
      const queue = $("#f-issue-queue").checked;
      const made = await call("factory_create_issue", F.project, $("#f-issue-name").value, $("#f-issue-body").value, F.issueKind === "prd", queue);
      closeModals();
      if (F.issueFromDescribe) { F.describe[F.project] = ""; const box = $("#f-describe-input"); if (box) { box.value = ""; window.CA.autosize(box); } }
      toast(queue ? `Filed ${ref(made.item_id)} and queued it` : `Filed ${ref(made.item_id)} in the backlog`, "success");
      world?.spark($("#f-describe-go"), "ok", 24);
      if (F.tab !== "board") setTab("board");
      await Promise.all([loadBoard(), queue ? null : loadBacklog(true)]);
      loadOverview();
    } catch { /* shown */ } finally { button.disabled = false; }
  }

  async function submitFix(e) {
    e.preventDefault();
    const [pid, id] = [F.itemProject, F.item];
    try {
      await call("factory_fix", pid, id, $("#f-fix-text").value);
      closeModals();
      toast(`${ref(id)} is queued for an agent to rework`, "success");
      refresh();
    } catch { /* shown */ }
  }

  async function shellAction(action, el) {
    const p = project();
    const o = F.overview;
    if (action === "reload") { $("#f-offline-msg").textContent = "Checking…"; return void refresh(); }
    if (action === "connect") return void openConnect();
    if (action === "setup") return void window.Setup?.open();
    if (action === "new-issue") return void openIssue();
    if (action === "dashboard") return void (o.dashboard_url && api().open_url(o.dashboard_url));
    if (action === "open-repo") return void api().open_url(p.repo_url);
    if (action === "open-hooks") return void api().open_url(`${p.repo_url.replace(/\.git$/, "")}/settings/hooks`);
    if (action === "copy-hook-url") { await copyText(F.hook?.url || ""); return void toast("Payload URL copied"); }
    if (action === "copy-hook-secret") {
      return void act("hook-secret", async () => { await copyText(await call("factory_copy_webhook_secret")); toast("Webhook secret copied"); });
    }
    if (action === "create-hook") {
      return void act("create-hook", async () => {
        el.disabled = true;
        try {
          const r = await call("factory_create_webhook", p.id);
          toast(r.ok ? (r.existing ? "The webhook is already set up on GitHub." : "Webhook created on GitHub.") : `Couldn't create it: ${r.error}`, r.ok ? "success" : "error");
        } finally { el.disabled = false; }
      });
    }
    if (action === "sync") {
      return void act("sync", async () => {
        el.disabled = true;
        try {
          const r = await call("factory_sync");
          toast(r.paused ? "The factory is paused, so nothing was started." : `Synced ${plural(r.synced || 0, "project")}, started ${plural(r.started || 0, "agent")}${r.reaped ? `, reassigned ${r.reaped}` : ""}.`, "success");
          await Promise.all([refresh(), F.tab === "board" ? loadBacklog(true) : null]);
        } finally { el.disabled = false; }
      });
    }
    if (action === "pause-all") {
      return void act("pause", async () => { await call("factory_pause", null, !o.paused); toast(o.paused ? "Factory resumed" : "Factory paused. Agents already working will finish."); await loadOverview(); });
    }
    if (action === "pause-project") {
      return void act("pause", async () => { await call("factory_pause", p.id, !p.paused); toast(p.paused ? `${p.id} resumed` : `${p.id} paused. Agents already working will finish.`); await loadOverview(); });
    }
    if (action === "remove-project") {
      const ok = await confirmDialog({ title: `Remove ${p.id}?`, body: "The factory stops starting agents for this project. Nothing in the repo or tracker is deleted.", ok: "Remove project" });
      if (!ok) return;
      return void act("remove", async () => { await call("factory_remove_project", p.id, false); toast(`Removed ${p.id}`); F.project = null; await loadOverview(); selectProject(null); });
    }
  }

  // ---------------------------------------------------------------- wiring
  function wire() {
    $("#f-project-list").onclick = (e) => {
      if (e.target.closest("[data-connect]")) return void openConnect();
      const b = e.target.closest("[data-project]");
      if (b) selectProject(b.dataset.project);
    };

    $("#view-factory").addEventListener("click", (e) => {
      const drawerBtn = e.target.closest("[data-item-action]");
      if (drawerBtn) return void itemAction(drawerBtn.dataset.itemAction);
      const drawerTab = e.target.closest("[data-drawer-tab]");
      if (drawerTab) return void setDrawerTab(drawerTab.dataset.drawerTab);
      const toggle = e.target.closest("[data-event]");
      if (toggle) { const k = toggle.dataset.event; F.openEvents.has(k) ? F.openEvents.delete(k) : F.openEvents.add(k); return void renderDrawer(); }
      const art = e.target.closest("[data-artifact]");
      if (art) return void openArtifact(art.dataset.artifact);
      const go = e.target.closest("[data-goto]");
      if (go) return void openItem(F.itemProject, go.dataset.goto);
      const link = e.target.closest(".dr-desc a[href]");
      if (link) { e.preventDefault(); return void api().open_url(link.href); }
      const tab = e.target.closest("[data-ftab]");
      if (tab) return void setTab(tab.dataset.ftab);
      const action = e.target.closest("[data-f]");
      if (action) return void shellAction(action.dataset.f, action);
      const rel = e.target.closest("[data-related]");
      if (rel) return void relatedAction(rel.dataset.related, rel);
      const tracker = e.target.closest("[data-tracker]");
      if (tracker) return void switchTracker(tracker.closest("form"), tracker.dataset.tracker);
      const bl = e.target.closest("[data-backlog]");
      if (bl) return void backlogAction(bl.dataset.backlog, bl.dataset.id);
      const blCard = e.target.closest("[data-backlog-card]");
      if (blCard) return void openBacklogIssue(blCard.dataset.backlogCard);
      const item = e.target.closest("[data-item]");
      if (item) {
        const pid = item.dataset.project || F.project;
        if (pid !== F.project) selectProject(pid);
        return void openItem(pid, item.dataset.item);
      }
      const proj = e.target.closest(".f-project[data-project]");
      if (proj) return void selectProject(proj.dataset.project);
      // A click on the board's empty space closes the drawer.
      if ((F.item || F.backlogItem) && !e.target.closest(".f-drawer") && e.target.closest(".board, .f-feed")) closeDrawer();
    });
    $("#view-factory").addEventListener("input", (e) => {
      const n = e.target.dataset?.relatedNote;
      if (n !== undefined && F.related.list[+n]) F.related.list[+n].note = e.target.value;
    });
    $("#view-factory").addEventListener("keydown", (e) => {   // Enter in the picker adds the repo; it must not save the form
      if (e.key === "Enter" && e.target.id === "f-related-input") { e.preventDefault(); relatedAction("add", e.target); }
    });
    $("#view-factory").addEventListener("submit", (e) => {
      if (e.target.id === "f-settings-form") { e.preventDefault(); submitProject(e.target); }
    });

    $("#f-project-form").addEventListener("click", (e) => { const t = e.target.closest("[data-tracker]"); if (t) switchTracker($("#f-project-form"), t.dataset.tracker); });
    $("#f-project-form").addEventListener("click", (e) => { if (e.target.closest("[data-close]")) closeModals(); });
    $("#f-project-form").addEventListener("click", (e) => { const m = e.target.closest("[data-repo-mode]"); if (m && m.dataset.repoMode !== F.repoMode) setRepoMode($("#f-project-form"), m.dataset.repoMode); });
    // A new repo's name is a good default for the project's name.
    $("#f-project-form").addEventListener("input", (e) => {
      const form = $("#f-project-form");
      if (e.target.name === "id") form.dataset.named = "1";
      if (e.target.name === "repo_name" && !form.dataset.named) {
        form.elements.id.value = e.target.value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 31);
      }
    });
    $("#f-issue-queue").onchange = () => setIssueKind(F.issueKind);
    $("#f-project-form").onsubmit = (e) => { e.preventDefault(); submitProject(e.target); };
    $("#f-issue-kind").onclick = (e) => { const b = e.target.closest("[data-kind]"); if (b) setIssueKind(b.dataset.kind); };
    $("#f-issue-form").onsubmit = submitIssue;
    $("#f-issue-body").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submitIssue(e); });
    $("#f-fix-form").onsubmit = submitFix;
    $("#f-fix-text").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submitFix(e); });
    document.addEventListener("visibilitychange", () => { if (F.active && !document.hidden) refresh(); });
  }

  window.Factory = {
    /** The sidebar switched to Factory. */
    async enter() {
      F.active = true;
      if (!F.overview) {
        $("#f-offline").hidden = $("#f-onboard").hidden = $("#f-main").hidden = true;
        $("#f-loading").hidden = false;
      }
      startPolling();
      const first = !F.overview;
      await loadOverview();
      if (!F.active) return;
      const projects = F.overview?.projects || [];
      // With a single project there's nothing to choose between: go to its board.
      if (first && projects.length === 1) selectProject(projects[0].id);
      else if (F.project) setTab(F.tab);
    },
    leave() { F.active = false; stopPolling(); window.Assistant?.hide(); },
    /** Escape: close the drawer. */
    escape() { return closeDrawer(); },
    /** Keyboard shortcuts while the Factory is showing. Returns true when handled. */
    key(e, mod) {
      if (!mod || e.shiftKey) return false;
      const k = e.key.toLowerCase();
      if (["1", "2", "3", "4", "5"].includes(k)) {   // never let these reach the hidden Tasks tabs
        e.preventDefault();
        const tab = ["board", "activity", "assistant", "settings"][+k - 1];
        if (F.project && tab) setTab(tab);
        return true;
      }
      if (k === "n") {   // jump to the "describe a task" box
        e.preventDefault();
        if (F.project) { if (F.tab !== "board") setTab("board"); setTimeout(() => $("#f-describe-input")?.focus(), 0); }
        return true;
      }
      if (k === "r") { e.preventDefault(); refresh(); return true; }
      return false;
    },
    /** Keep the sidebar badge fresh while the Tasks side is showing. */
    async peek() {
      try {
        const o = await api().factory_overview();
        const n = o.working?.length || 0;
        void n;
      } catch { /* not connected; no badge */ }
    },
  };

  wire();
})();
