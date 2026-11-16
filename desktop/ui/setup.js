// First-run setup wizard: choose the AWS account, check what the deploy
// needs, store the GitHub token, and deploy AWS Startup Factory into that account.
// Backed by desktop/setup_api.py. Opens by itself when no runtime is
// configured; reopen it from Settings.
(() => {
  "use strict";

  const { $, $$, esc, api, call, toast, errMsg, ICONS } = window.CA;

  const STEPS = [
    { key: "account", title: "AWS account", sub: "Where it runs" },
    { key: "requirements", title: "Requirements", sub: "What the deploy needs" },
    { key: "github", title: "GitHub", sub: "How agents reach your repos" },
    { key: "deploy", title: "Deploy", sub: "Create it in your account" },
  ];
  const TOKEN_URL = "https://github.com/settings/tokens/new?scopes=repo&description=AWS%20Startup%20Factory";

  const W = {
    open: false, step: "account", state: null,
    identity: null,       // setup_use_account() result once the account is confirmed
    checks: null, token: null, deploy: null,
    lines: [], logOpen: false, timer: null, busy: false, done: false,
  };

  const stepIndex = (key = W.step) => STEPS.findIndex((s) => s.key === key);
  const spinner = '<span class="spinner"></span>';
  const fmtTime = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

  // What's finished, which decides how far ahead the rail lets you jump.
  const complete = {
    account: () => !!W.identity,
    requirements: () => !!W.checks && W.checks.every((c) => c.ok || !c.blocking),
    github: () => !!W.token?.stored && W.token.valid !== false,
    deploy: () => W.done,
  };

  function renderRail() {
    const at = stepIndex();
    $("#setup-steps").innerHTML = STEPS.map((s, i) => {
      const done = complete[s.key]();
      const reachable = i <= at || STEPS.slice(0, i).every((p) => complete[p.key]());
      return `<li><button class="setup-step${s.key === W.step ? " now" : ""}${done ? " done" : ""}" data-step="${s.key}" ${reachable && !W.deploy?.running ? "" : "disabled"}>
        <i>${done ? ICONS.check : i + 1}</i><span><b>${s.title}</b><em>${s.sub}</em></span></button></li>`;
    }).join("");
  }

  function foot(next, { label = "Continue", enabled = true, back = true } = {}) {
    const i = stepIndex();
    return `<div class="setup-foot">
      ${back && i > 0 ? `<button class="btn btn-ghost" data-go="${STEPS[i - 1].key}">Back</button>` : ""}
      <span class="spacer"></span>
      ${next ? `<button class="btn btn-primary btn-lg" data-go="${next}" ${enabled ? "" : "disabled"}>${label}</button>` : ""}
    </div>`;
  }

  // ---------------------------------------------------------------- steps
  function accountHtml() {
    const s = W.state;
    const id = W.identity;
    const profiles = ['<option value="">Default credentials</option>']
      .concat(s.profiles.map((p) => `<option value="${esc(p)}" ${p === s.profile ? "selected" : ""}>${esc(p)}</option>`)).join("");
    const regions = s.regions.map((r) => `<option ${r === s.region ? "selected" : ""}>${r}</option>`).join("");
    const none = !s.profiles.length && !s.has_env_credentials;
    return `
      <h1>Which AWS account should it run in?</h1>
      <p class="setup-lede">AWS Startup Factory is deployed into your own account: the agent sandboxes, the queue, and your GitHub token all live there. Nothing is sent anywhere else.</p>
      ${none ? `<div class="dr-note warn"><b>No AWS credentials found on this Mac.</b> Install the AWS CLI and run <code>aws configure</code> (or <code>aws configure sso</code>) in a terminal, then press “Look again”.</div>` : ""}
      <div class="setup-card">
        <div class="f-grid">
          <label class="field"><span>Credentials profile</span><select id="su-profile">${profiles}</select>
            <small>From <code>~/.aws</code>. It needs permission to create IAM roles, Lambda functions and the other resources listed at the last step; an administrator profile works.</small></label>
          <label class="field"><span>Region</span><select id="su-region">${regions}</select>
            <small>Regions where the agent runtime is available.</small></label>
        </div>
        <div class="f-row-actions">
          <button class="btn btn-secondary" data-su="check-account">${W.busy ? spinner : ""}Check this account</button>
          ${none ? '<button class="btn btn-ghost" data-su="reload">Look again</button>' : ""}
        </div>
        ${id ? `<div class="conn-result ok"><dl>
            <dt>Account</dt><dd>${esc(id.account)}</dd>
            <dt>Signed in as</dt><dd title="${esc(id.arn)}">${esc(id.arn.split(":").pop())}</dd>
            <dt>Region</dt><dd>${esc(id.region)}</dd>
            ${id.existing.runtime_arn ? `<dt>Found</dt><dd>AWS Startup Factory is already deployed here</dd>` : ""}
          </dl></div>` : ""}
      </div>
      ${foot("requirements", { enabled: !!id })}`;
  }

  function requirementsHtml() {
    const rows = (W.checks || []).map((c) => `
      <div class="su-check ${c.ok ? "ok" : c.blocking ? "bad" : "warn"}">
        <span class="ev-icon ${c.ok ? "ok" : c.blocking ? "bad" : ""}">${c.ok ? ICONS.check : c.blocking ? ICONS.x : ICONS.alert}</span>
        <div><b>${esc(c.label)}</b><span>${esc(c.detail)}</span>${c.ok ? "" : `<p>${esc(c.fix)}</p>`}</div>
      </div>`).join("");
    const blocked = W.checks && !complete.requirements();
    return `
      <h1>A few things the deploy needs</h1>
      <p class="setup-lede">The agent's sandbox image is built on this Mac and uploaded to your account, so Docker has to be running. Agents think with a Claude model on Amazon Bedrock, which your account has to have access to.</p>
      <div class="setup-card">
        ${W.checks ? rows : `<div class="loading" style="justify-content:flex-start">${spinner}Checking this Mac and your account…</div>`}
        <details class="f-more"><summary>Model</summary>
          <label class="field" style="margin-top:12px"><span>Bedrock model id</span><input id="su-model" class="code" value="${esc(W.state.model_id)}" spellcheck="false">
            <small>The inference profile agents use. The default follows your region.</small></label>
        </details>
        <div class="f-row-actions"><button class="btn btn-secondary" data-su="recheck" ${W.checks ? "" : "disabled"}>Check again</button></div>
      </div>
      ${foot("github", { enabled: !!W.checks && !blocked })}`;
  }

  function githubHtml() {
    const t = W.token;
    let status = `<div class="loading" style="justify-content:flex-start">${spinner}Looking for a stored token…</div>`;
    if (t) {
      status = t.stored && t.valid !== false
        ? `<div class="conn-result ok"><dl><dt>Stored token</dt><dd>${esc(t.login)} · ${esc(t.kind)}${t.scopes?.length ? ` · ${esc(t.scopes.join(", "))}` : ""}</dd></dl></div>`
        : t.stored ? `<div class="conn-result bad">${esc(t.error || "The stored token doesn't work.")} Paste a new one below.</div>`
        : t.error ? `<div class="conn-result bad">${esc(t.error)}</div>` : "";
    }
    const have = complete.github();
    return `
      <h1>Give agents access to GitHub</h1>
      <p class="setup-lede">Agents clone your repos, push branches and open pull requests with a GitHub token. It's stored in AWS Secrets Manager in your account, and this app never shows it again.</p>
      <div class="setup-card">
        ${status}
        <ol class="su-how">
          <li><button class="linkish" data-su="open-token-page">Create a token on GitHub</button> with the <code>repo</code> scope ticked (the link fills that in). It can reach every repo your account can, create new ones, and manage webhooks.</li>
          <li>Copy the token and paste it here.</li>
        </ol>
        <label class="field"><span>${have ? "Replace the token" : "GitHub token"}</span>
          <input id="su-token" type="password" class="code" placeholder="ghp_… or github_pat_…" autocomplete="off" spellcheck="false">
          <small>A fine-grained token also works if it covers all repositories with read and write access to Contents, Issues, Pull requests, Webhooks and Administration.</small></label>
        <div class="f-row-actions"><button class="btn btn-secondary" data-su="save-token">${W.busy ? spinner : ""}Check and store it</button></div>
      </div>
      ${foot("deploy", { enabled: have })}`;
  }

  function deployHtml() {
    const d = W.deploy;
    const id = W.identity;
    if (W.done) {
      return `
        <div class="su-done">
          <div class="su-done-mark">${ICONS.check}</div>
          <h1>You're set up</h1>
          <p class="setup-lede">AWS Startup Factory is running in account ${esc(id?.account || "")} (${esc(id?.region || W.state.region)}). Connect a repo, describe what you want built, and agents take it from there.</p>
          <div class="f-row-actions" style="justify-content:center">
            <button class="btn btn-primary btn-lg" data-su="finish-factory">Connect your first project</button>
          </div>
        </div>`;
    }
    if (d?.started && (d.running || d.ok === false)) {
      const at = d.stages.findIndex((s) => s.key === d.stage);
      const stages = d.stages.map((s, i) => {
        const state = d.ok === false && i === at ? "bad" : i < at ? "done" : i === at ? "now" : "";
        return `<div class="su-stage ${state}"><i>${state === "done" ? ICONS.check : state === "bad" ? ICONS.x : state === "now" ? spinner : ""}</i>${esc(s.label)}</div>`;
      }).join("");
      return `
        <h1>${d.running ? "Deploying to your account…" : "The deploy didn't finish"}</h1>
        <p class="setup-lede">${d.running ? "This usually takes 5 to 10 minutes; most of it is building and uploading the agent image. You can leave this window open and do something else." : "Nothing is lost: fix the problem below and deploy again. It picks up what's already there."}</p>
        <div class="setup-card">
          <div class="su-stages">${stages}</div>
          ${d.ok === false ? `<div class="dr-note bad">${esc(d.error || "The deploy failed.")}</div>` : ""}
          <div class="f-row-actions">
            <span class="muted" id="su-elapsed">${d.running ? `Elapsed ${fmtTime(d.elapsed)}` : ""}</span><span class="spacer"></span>
            <button class="btn btn-ghost btn-sm" data-su="toggle-log">${W.logOpen ? "Hide log" : "Show log"}</button>
            ${d.running ? '<button class="btn btn-secondary btn-sm" data-su="cancel-deploy">Cancel</button>' : '<button class="btn btn-primary" data-su="deploy">Deploy again</button>'}
          </div>
          ${W.logOpen ? `<pre class="pv-log su-log" id="su-log">${esc(W.lines.slice(-400).join("\n") || "No output yet.")}</pre>` : ""}
        </div>
        ${d.running ? "" : foot(null)}`;
    }
    const existing = id?.existing?.runtime_arn;
    return `
      <h1>${existing ? "AWS Startup Factory is already deployed here" : "Ready to deploy"}</h1>
      <p class="setup-lede">${existing
        ? `Account ${esc(id.account)} already has a deployment in ${esc(id.region)}. Use it as it is, or update it to this version of the app.`
        : `This creates everything AWS Startup Factory needs in account ${esc(id?.account || "")}, region ${esc(id?.region || W.state.region)}.`}</p>
      <div class="setup-card">
        <ul class="su-creates">
          <li><b>Agent runtime</b><span>Bedrock AgentCore Runtime, a container registry for its image, and an IAM role for the sandboxes</span></li>
          <li><b>Factory</b><span>A DynamoDB table, three Lambda functions, an SQS queue, a one-minute schedule and a webhook endpoint</span></li>
          <li><b>Storage and monitoring</b><span>Two S3 buckets, a CloudWatch dashboard and alarms</span></li>
        </ul>
        <p class="muted" style="margin:0">Idle, this costs close to nothing. You pay AWS for sandbox time and Bedrock model usage while agents work.</p>
        <label class="field"><span>Alert email <em>(optional)</em></span><input id="su-email" type="email" placeholder="you@example.com" value="${esc(W.state.alarm_email)}">
          <small>Notified when an item fails or the factory itself has a problem. AWS sends a confirmation link first.</small></label>
      </div>
      <div class="setup-foot">
        <button class="btn btn-ghost" data-go="github">Back</button><span class="spacer"></span>
        ${existing ? '<button class="btn btn-secondary btn-lg" data-su="deploy">Update it</button><button class="btn btn-primary btn-lg" data-su="adopt">Use this deployment</button>'
          : '<button class="btn btn-primary btn-lg" data-su="deploy">Deploy to my account</button>'}
      </div>`;
  }

  function render() {
    renderRail();
    const html = { account: accountHtml, requirements: requirementsHtml, github: githubHtml, deploy: deployHtml }[W.step]();
    $("#setup-body").innerHTML = html;
    const log = $("#su-log");
    if (log) log.scrollTop = log.scrollHeight;
  }

  // ---------------------------------------------------------------- flow
  async function go(step) {
    if (W.deploy?.running && step !== "deploy") return;
    // Carry what's typed on this screen before it's replaced.
    if ($("#su-model")) W.state.model_id = $("#su-model").value.trim() || W.state.model_id;
    W.step = step;
    render();
    if (step === "requirements" && !W.checks) loadChecks();
    if (step === "github" && !W.token) loadToken();
  }

  async function loadChecks() {
    W.checks = null;
    render();
    try { W.checks = await api().setup_check_requirements(W.state.model_id); } catch (e) { W.checks = [{ key: "error", label: "Couldn't run the checks", ok: false, blocking: true, detail: errMsg(e), fix: "" }]; }
    if (W.step === "requirements") render();
  }

  async function loadToken() {
    try { W.token = await api().setup_token_status(); } catch (e) { W.token = { stored: false, error: errMsg(e) }; }
    if (W.step === "github") render();
  }

  async function checkAccount() {
    if (W.busy) return;
    const [profile, region] = [$("#su-profile").value, $("#su-region").value];
    W.busy = true; W.state.profile = profile; W.state.region = region;
    render();
    try {
      W.identity = await call("setup_use_account", profile, region);
      W.state.model_id = W.identity.model_id;
      W.checks = W.token = null;   // they describe the previous account
      W.done = false;
    } catch { W.identity = null; } finally { W.busy = false; render(); }
  }

  async function saveToken() {
    if (W.busy) return;
    const token = $("#su-token").value;
    if (!token.trim()) { toast("Paste the token first.", "error"); return; }
    W.busy = true; render();
    try {
      W.token = await call("setup_save_token", token);
      toast(`Stored the token for ${W.token.login}`, "success");
    } catch { /* shown */ } finally { W.busy = false; render(); }
  }

  async function startDeploy() {
    const email = $("#su-email")?.value ?? W.state.alarm_email;
    W.state.alarm_email = email;
    W.lines = [];
    try { W.deploy = await call("setup_deploy", { alarm_email: email, model_id: W.state.model_id }); } catch { return; }
    W.lines = [...(W.deploy.lines || [])];
    render();
    follow();
  }

  function follow() {
    clearInterval(W.timer);
    W.timer = setInterval(async () => {
      let d;
      try { d = await api().setup_deploy_status(W.lines.length); } catch { return; }
      const stageChanged = d.stage !== W.deploy?.stage;
      W.lines.push(...(d.lines || []));
      W.deploy = d;
      if (!d.running) {
        clearInterval(W.timer);
        if (d.ok) { W.done = true; await window.CA.reloadSettings(); window.CA.world?.celebrate(); }
        else W.logOpen = true;
        if (W.open) render();
        return;
      }
      if (!W.open || W.step !== "deploy") return;
      if (stageChanged) render();
      else {   // only the moving parts, so the page doesn't flicker
        const el = $("#su-elapsed"); if (el) el.textContent = `Elapsed ${fmtTime(d.elapsed)}`;
        const log = $("#su-log");
        if (log && d.lines?.length) { log.textContent = W.lines.slice(-400).join("\n"); log.scrollTop = log.scrollHeight; }
      }
    }, 1000);
  }

  async function action(name) {
    if (name === "check-account") return void checkAccount();
    if (name === "reload") { W.state = await api().setup_state(); return void render(); }
    if (name === "recheck") { W.state.model_id = $("#su-model").value.trim() || W.state.model_id; return void loadChecks(); }
    if (name === "open-token-page") return void api().open_url(TOKEN_URL);
    if (name === "save-token") return void saveToken();
    if (name === "deploy") return void startDeploy();
    if (name === "cancel-deploy") return void call("setup_cancel_deploy");
    if (name === "toggle-log") { W.logOpen = !W.logOpen; return void render(); }
    if (name === "adopt") {
      try { await call("setup_adopt", W.identity.existing.runtime_arn); } catch { return; }
      W.done = true;
      await window.CA.reloadSettings();
      return void render();
    }
    if (name === "finish-factory") { close(); window.CA.setMode("factory"); return; }
  }

  async function open() {
    W.open = true;
    $("#setup").hidden = false;
    $("#setup-body").innerHTML = `<div class="loading">${spinner}Loading…</div>`;
    try { W.state = await api().setup_state(); } catch (e) { $("#setup-body").innerHTML = `<div class="dr-note bad">${esc(errMsg(e))}</div>`; return; }
    if (W.state.deploy?.running) { W.deploy = W.state.deploy; W.lines = [...(W.deploy.lines || [])]; W.step = "deploy"; follow(); }
    else if (!W.identity) W.step = "account";
    render();
  }

  function close() {
    W.open = false;
    $("#setup").hidden = true;
    if (W.deploy?.running) toast("The deploy keeps running. Reopen setup from Settings to watch it.");
  }

  $("#setup").addEventListener("click", (e) => {
    const step = e.target.closest("[data-step], [data-go]");
    if (step) return void go(step.dataset.step || step.dataset.go);
    const a = e.target.closest("[data-su]");
    if (a) return void action(a.dataset.su);
  });
  $("#setup").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.id === "su-token") { e.preventDefault(); saveToken(); }
  });
  $("#setup-close").onclick = close;

  window.Setup = { open, close, isOpen: () => W.open };
})();
