// Illustrated scenes: a flat, warm illustration that changes with the view.
// The computer stays at the center of every scene while the world around it
// changes - the desk while you write a task, the workshop while the agent
// works, the garden when it's ready, and so on. Each scene also sets the
// page palette (see [data-scene] in styles.css). app.js drives it through
// window.World.
(() => {
  "use strict";

  const SCENES = {
    desk:     { num: "01", name: "the desk",     mood: "Tell the agent what to build.",             dot: "#e8892f" },
    workshop: { num: "02", name: "the workshop", mood: "The agent is building in its sandbox.",     dot: "#f06a2c" },
    garden:   { num: "03", name: "the garden",   mood: "Work's done and ready for your review.",    dot: "#2f9e5b" },
    review:   { num: "04", name: "the review",   mood: "Every change, line by line.",               dot: "#3563d9" },
    lab:      { num: "05", name: "the lab",      mood: "A shell straight into the sandbox.",        dot: "#6a47e8" },
    studio:   { num: "06", name: "the studio",   mood: "See the app the agent built.",              dot: "#cc3a6d" },
    night:    { num: "07", name: "the night",    mood: "The sandbox is asleep. Pushed work is safe.", dot: "#2e3262" },
    factory:  { num: "08", name: "the factory",  mood: "Agents working the backlog on their own.",  dot: "#12908a" },
  };
  const ORDER = Object.keys(SCENES);
  const FONT = 'font-family="ui-rounded, -apple-system, system-ui, sans-serif"';
  const MONO = 'font-family="ui-monospace, Menlo, monospace"';

  // ---------------------------------------------------------------- pieces
  // pop: pops in when the scene appears (d = stagger step).
  // layer: shifts a little with the cursor (z = depth).
  // prop: wiggles when clicked.
  const pop = (d, body, cls = "") => `<g class="pop ${cls}" style="--d:${d}">${body}</g>`;
  const layer = (z, body) => `<g class="layer" style="--z:${z}">${body}</g>`;
  const prop = (body) => `<g class="prop">${body}</g>`;

  const backdrop = (extra = "") => `<circle cx="250" cy="176" r="152" class="blob"/>${extra}`;

  const desk = (top, edge) => `
    <rect x="26" y="288" width="428" height="12" rx="6" fill="${top}"/>
    <rect x="46" y="300" width="388" height="9" rx="3" fill="${edge}"/>`;

  const keyboard = (key = "#f3eee6", line = "#d8cfc2") => `
    <g class="kbd">
      <rect x="176" y="278" width="148" height="10" rx="3" fill="${key}" stroke="${line}"/>
      <rect x="184" y="280.5" width="132" height="2" rx="1" fill="${line}"/>
      <rect x="184" y="284" width="132" height="2" rx="1" fill="${line}"/>
    </g>
    <ellipse cx="346" cy="286" rx="11" ry="4.5" fill="${key}" stroke="${line}"/>`;

  // The hero of every scene. Screen area: x 148-352, y 94-222.
  const monitor = (screen, inner) => `
    <ellipse cx="250" cy="290" rx="124" ry="6" fill="#000" opacity=".08"/>
    <path d="M236 234h28l7 34h-42z" fill="#3b3742"/>
    <rect x="202" y="264" width="96" height="11" rx="5.5" fill="#2d2a32"/>
    <rect x="138" y="84" width="224" height="154" rx="14" fill="#2d2a32"/>
    <g class="screen"><rect x="148" y="94" width="204" height="128" rx="6" fill="${screen}"/>${inner}</g>
    <circle cx="250" cy="230" r="2.5" fill="#6b6572"/>`;

  const chrome = (title, bar = "#f1ebe2", ink = "#9a8f82") => `
    <path d="M154 94h192a6 6 0 0 1 6 6v8H148v-8a6 6 0 0 1 6-6z" fill="${bar}"/>
    <circle cx="156" cy="101" r="2" fill="#f0776a"/><circle cx="163" cy="101" r="2" fill="#f5c04e"/><circle cx="170" cy="101" r="2" fill="#62c07a"/>
    <text x="250" y="103.5" font-size="6.5" text-anchor="middle" fill="${ink}" ${FONT}>${title}</text>`;

  const appSidebar = (bg, dots) => `
    <rect x="148" y="108" width="30" height="114" fill="${bg}"/>
    ${dots.map((c, i) => `<circle cx="163" cy="${122 + i * 16}" r="5" fill="${c}"/>`).join("")}`;

  const sparkle = (x, y, s, fill, delay = 0) =>
    `<g transform="translate(${x} ${y}) scale(${s})"><path class="twinkle" style="animation-delay:${delay}s" d="M0-8 2-2 8 0 2 2 0 8-2 2-8 0-2-2z" fill="${fill}"/></g>`;

  const steam = (x, y, color) => [0, 1].map((i) =>
    `<path class="steam" style="animation-delay:${i * 1.1}s" d="M${x + i * 8} ${y}q-4-6 0-12t0-12" stroke="${color}" stroke-width="2.5" fill="none" stroke-linecap="round"/>`).join("");

  const mug = (x, y, color, steamColor) => prop(`
    ${steam(x + 6, y - 4, steamColor)}
    <path d="M${x + 22} ${y + 6}a6 6 0 0 1 0 12" stroke="${color}" stroke-width="3.5" fill="none"/>
    <rect x="${x}" y="${y}" width="24" height="24" rx="5" fill="${color}"/>
    <rect x="${x + 4}" y="${y + 5}" width="16" height="3" rx="1.5" fill="#fff" opacity=".35"/>`);

  const lamp = (shade, glow) => prop(`
    ${glow ? `<path class="glow" d="M104 202 214 288H64z" fill="${glow}" opacity=".35"/>` : ""}
    <ellipse cx="90" cy="286" rx="22" ry="5" fill="#4a3a33"/>
    <path d="M90 284 76 216 118 178" stroke="#4a3a33" stroke-width="5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
    <circle cx="76" cy="216" r="4.5" fill="#4a3a33"/>
    <g transform="translate(118 178) rotate(32)"><path d="M-16 0h32l12 28h-56z" fill="${shade}"/><rect x="-6" y="-6" width="12" height="7" rx="3" fill="#4a3a33"/></g>`);

  function gear(cx, cy, r, n, fill, hub) {
    const w = Math.PI / n, pts = [];
    const p = (a, rad) => `${(cx + Math.cos(a) * rad).toFixed(1)},${(cy + Math.sin(a) * rad).toFixed(1)}`;
    for (let i = 0; i < n; i++) {
      const a = i * 2 * w, th = r * 0.24;
      pts.push(p(a - w * 0.55, r), p(a - w * 0.32, r + th), p(a + w * 0.32, r + th), p(a + w * 0.55, r));
    }
    return `<polygon points="${pts.join(" ")}" fill="${fill}"/><circle cx="${cx}" cy="${cy}" r="${r}" fill="${fill}"/><circle cx="${cx}" cy="${cy}" r="${r * 0.32}" fill="${hub}"/>`;
  }

  const box = (x, y, w, h, fill, tape) => `
    <rect x="${x}" y="${y}" width="${w}" height="${h}" rx="3" fill="${fill}"/>
    <rect x="${x + w / 2 - 5}" y="${y}" width="10" height="${h}" fill="${tape}"/>
    <rect x="${x}" y="${y + h - 5}" width="${w}" height="5" rx="2" fill="#000" opacity=".07"/>`;

  // ---------------------------------------------------------------- scenes
  const BUILD = {
    desk: () => `
      ${backdrop(`${sparkle(126, 96, 1, "#f4b560", 0)}${sparkle(392, 150, 0.7, "#e8892f", 0.8)}${sparkle(170, 44, 0.6, "#e8892f", 1.6)}`)}
      ${layer(1, pop(1, lamp("#e8892f", "#ffd98a")))}
      ${pop(0, desk("#e4b98a", "#c99a6a"))}
      ${layer(2, pop(2, monitor("#fffdf8", `
        ${chrome("AWS Startup Factory")}
        ${appSidebar("#f6f1e9", ["#f4b560", "#7fa7f0", "#e79ac0"])}
        <text x="188" y="123" font-size="9" font-weight="800" fill="#4a2c17" ${FONT}>New task</text>
        <rect x="186" y="129" width="158" height="62" rx="5" fill="#fff" stroke="#eadfce"/>
        ${[120, 140, 96, 132, 70].map((w, i) => `<rect class="tline" data-line="${i}" x="192" y="${136 + i * 10}" width="${w}" height="5" rx="2.5"/>`).join("")}
        <rect class="blink" x="192" y="185" width="1.6" height="6" fill="#4a2c17"/>
        <rect x="300" y="198" width="44" height="15" rx="7.5" fill="#e8892f"/>
        <text x="322" y="208" font-size="7" font-weight="800" text-anchor="middle" fill="#fff" ${FONT}>Start</text>`))
        + pop(3, prop(`<g transform="rotate(8 344 86)"><rect x="330" y="70" width="30" height="28" rx="2" fill="#ffd76a"/><rect x="335" y="78" width="18" height="2.5" rx="1" fill="#d9a83a"/><rect x="335" y="84" width="13" height="2.5" rx="1" fill="#d9a83a"/></g>`))
        + pop(3, keyboard()))}
      ${layer(3, pop(4, prop(`
        <g class="sway o-b">
          <path d="M398 250c0-20-6-36-14-46" stroke="#4a9460" stroke-width="3" fill="none"/>
          <ellipse cx="386" cy="214" rx="10" ry="25" transform="rotate(-24 386 214)" fill="#5aa56f"/>
          <ellipse cx="412" cy="208" rx="10" ry="29" transform="rotate(20 412 208)" fill="#7cc08b"/>
          <ellipse cx="398" cy="198" rx="8" ry="24" transform="rotate(-4 398 198)" fill="#4a9460"/>
        </g>
        <path d="M380 252h40l-6 36h-28z" fill="#e8892f"/><rect x="376" y="246" width="48" height="9" rx="3" fill="#d97a22"/>`)))}
      ${layer(3, pop(5, mug(326, 262, "#3d6fe0", "#d4c2ad")))}
      ${layer(4, pop(6, `<g class="plane"><path d="M0 0 34 12 0 22 6 12z" fill="#fff" stroke="#4a2c17" stroke-width="2" stroke-linejoin="round" transform="translate(96 62) rotate(-12)"/></g>`))}`,

    workshop: () => `
      ${backdrop()}
      ${layer(1, pop(0, `
        <g class="spin">${gear(150, 96, 36, 10, "#f3a35b", "#d9884a")}</g>
        <g class="spin-rev">${gear(208, 56, 21, 8, "#e0763a", "#b95a27")}</g>
        <g class="spin">${gear(358, 72, 27, 9, "#f6c08c", "#e0a067")}</g>`))}
      ${pop(0, desk("#d9a37a", "#b98458"))}
      ${layer(2, pop(1, prop(`
        ${box(52, 244, 70, 44, "#e9b477", "#f6d5a4")}
        ${box(62, 206, 52, 38, "#efc38d", "#f9dfb8")}
        <g class="bob">${box(72, 172, 36, 32, "#e9b477", "#f6d5a4")}</g>
        <circle cx="100" cy="266" r="9" fill="#fff" opacity=".85"/><path d="m95.5 266 3 3 5.5-6" stroke="#3fae6a" stroke-width="2.4" fill="none" stroke-linecap="round" stroke-linejoin="round"/>`)))}
      ${layer(2, pop(2, monitor("#fffaf5", `
        ${chrome("Working…", "#f7ebe0")}
        ${appSidebar("#fbf1e7", ["#f06a2c", "#ffb070", "#f2d3bb"])}
        <text x="188" y="123" font-size="9" font-weight="800" fill="#45200e" ${FONT}>Building</text>
        ${[0, 1, 2, 3].map((i) => {
          const y = 136 + i * 15;
          const icon = i < 2
            ? `<circle cx="193" cy="${y}" r="4.5" fill="#3fae6a"/><path d="m190.8 ${y} 1.6 1.6 3-3.2" stroke="#fff" stroke-width="1.5" fill="none" stroke-linecap="round"/>`
            : i === 2 ? `<circle class="spin" cx="193" cy="${y}" r="4" stroke="#f06a2c" stroke-width="1.8" fill="none" stroke-dasharray="14 6"/>`
            : `<circle cx="193" cy="${y}" r="4" stroke="#e6d6c6" stroke-width="1.6" fill="none"/>`;
          return `${icon}<rect x="202" y="${y - 2.5}" width="${[110, 84, 124, 70][i]}" height="5" rx="2.5" fill="${i < 2 ? "#ecd9c6" : i === 2 ? "#ffcfae" : "#f2e8de"}"/>`;
        }).join("")}
        <rect x="188" y="202" width="156" height="7" rx="3.5" fill="#f2e6da"/>
        <rect class="progress" x="188" y="202" width="156" height="7" rx="3.5" fill="#f06a2c"/>`) + pop(3, keyboard())))}
      ${layer(3, pop(4, prop(`
        <rect x="370" y="258" width="68" height="30" rx="5" fill="#e0463a"/>
        <path d="M390 258v-8a4 4 0 0 1 4-4h20a4 4 0 0 1 4 4v8" stroke="#a82e24" stroke-width="4" fill="none"/>
        <rect x="370" y="268" width="68" height="4" fill="#a82e24"/><rect x="398" y="265" width="12" height="9" rx="2" fill="#ffd76a"/>
        <g transform="translate(412 238) rotate(28)"><rect x="-4" y="-2" width="8" height="34" rx="4" fill="#8a94a6"/><path d="M-11-2a11 11 0 1 1 22 0h-6v-8h-10v8z" fill="#8a94a6"/></g>`)))}
      ${layer(4, pop(5, `${sparkle(236, 70, 0.9, "#ffb070", 0)}${sparkle(300, 58, 0.6, "#f06a2c", 0.5)}${sparkle(268, 40, 0.5, "#ffb070", 1)}`))}`,

    factory: () => `
      ${backdrop(`${sparkle(132, 60, 0.7, "#ffd166", 0.4)}${sparkle(318, 44, 0.6, "#12908a", 1.2)}`)}
      ${layer(1, pop(0, `
        <rect x="64" y="128" width="30" height="160" rx="3" fill="#8fd0c9"/>
        <rect x="59" y="120" width="40" height="12" rx="4" fill="#5fb3ab"/>
        <rect x="64" y="160" width="30" height="8" fill="#5fb3ab" opacity=".6"/>
        ${steam(72, 112, "#b9dedb")}
        <g class="spin">${gear(398, 96, 32, 10, "#ffd166", "#e0b040")}</g>
        <g class="spin-rev">${gear(438, 146, 19, 8, "#7ccfc6", "#4fa9a0")}</g>`))}
      ${pop(0, desk("#7fbfb8", "#5a9a93"))}
      ${layer(2, pop(1, monitor("#f7fdfc", `
        ${chrome("Factory", "#e3f3f1", "#6b9794")}
        ${["Queue", "Working", "Review"].map((t, c) => {
          const x = 156 + c * 66;
          const cards = [[18, 14, 0], [16, 0, 0], [14, 16, 0]][c].map((h, i, all) => {
            if (!h) return "";
            const y = 130 + all.slice(0, i).reduce((sum, v) => sum + (v ? v + 5 : 0), 0);
            const mark = c === 1
              ? `<circle class="spin" cx="${x + 9}" cy="${y + h / 2}" r="3.2" stroke="#12908a" stroke-width="1.6" fill="none" stroke-dasharray="11 5"/>`
              : c === 2 ? `<circle cx="${x + 9}" cy="${y + h / 2}" r="3.4" fill="#3fae6a"/><path d="m${x + 7.4} ${y + h / 2} 1.2 1.2 2.3-2.5" stroke="#fff" stroke-width="1.2" fill="none" stroke-linecap="round"/>`
              : `<circle cx="${x + 9}" cy="${y + h / 2}" r="3" stroke="#b5d6d2" stroke-width="1.4" fill="none"/>`;
            return `<rect x="${x + 3}" y="${y}" width="52" height="${h}" rx="3.5" fill="#fff" stroke="#d3e9e6"/>${mark}<rect x="${x + 16}" y="${y + h / 2 - 2}" width="${[30, 24, 33][i]}" height="4" rx="2" fill="${c === 1 ? "#bfe6e1" : "#dcebe9"}"/>`;
          }).join("");
          return `<rect x="${x}" y="112" width="58" height="104" rx="5" fill="#e9f5f3"/>
            <text x="${x + 6}" y="124" font-size="6.5" font-weight="800" fill="#0f3b3d" ${FONT}>${t}</text>${cards}`;
        }).join("")}`)))}
      ${layer(3, pop(2, `
        <rect x="26" y="268" width="428" height="17" rx="8.5" fill="#2d2a32"/>
        <rect x="34" y="271" width="412" height="3" rx="1.5" fill="#4a4652"/>
        ${[48, 106, 164, 222, 280, 338, 396, 432].map((x) => `<g class="spin"><circle cx="${x}" cy="279" r="4.5" fill="#6b6572"/><rect x="${x - 0.8}" y="275" width="1.6" height="8" fill="#2d2a32"/></g>`).join("")}
        ${[["#ffd166", "#fff1c2"], ["#f4a261", "#fbd3ae"], ["#8fd0c9", "#d2efeb"]].map(([fill, tape], i) =>
          `<g class="convey" style="animation-delay:${-i * 2.4}s">${box(34, 240, 34, 28, fill, tape)}</g>`).join("")}`))}
      ${layer(3, pop(3, prop(`
        <rect x="358" y="168" width="54" height="10" rx="3" fill="#3b3742"/>
        <rect x="366" y="178" width="8" height="90" fill="#57525f"/><rect x="396" y="178" width="8" height="90" fill="#57525f"/>
        <g class="bob"><rect x="381" y="176" width="8" height="34" fill="#8a94a6"/><rect x="372" y="208" width="26" height="12" rx="3" fill="#12908a"/>
          <path d="m379 214 3.5 3.5 6.5-7" stroke="#fff" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/></g>`)))}
      ${layer(4, pop(4, prop(`
        ${box(96, 222, 40, 30, "#efc38d", "#f9dfb8")}
        <g class="bob" style="animation-delay:.8s">${box(102, 194, 30, 26, "#e9b477", "#f6d5a4")}</g>`)))}`,

    garden: () => `
      ${backdrop()}
      ${layer(1, pop(0, `
        <g class="spin slow">${Array.from({ length: 10 }, (_, i) => `<rect x="106" y="40" width="8" height="18" rx="4" fill="#ffc94d" transform="rotate(${i * 36} 110 84)"/>`).join("")}</g>
        <circle cx="110" cy="84" r="24" fill="#ffd35c"/>`))}
      ${pop(0, desk("#d9c59b", "#bda77a"))}
      ${layer(2, pop(1, prop(`
        <g class="sway o-b">
          <path d="M90 246c-2-30-10-52-26-70M92 246c4-34 18-58 36-72M90 246c0-40 2-70 0-96" stroke="#237a45" stroke-width="3.5" fill="none" stroke-linecap="round"/>
          <ellipse cx="62" cy="172" rx="16" ry="30" transform="rotate(-40 62 172)" fill="#2f9e5b"/>
          <ellipse cx="130" cy="170" rx="16" ry="32" transform="rotate(44 130 170)" fill="#46b875"/>
          <ellipse cx="90" cy="146" rx="15" ry="32" fill="#2a8a50"/>
          <ellipse cx="70" cy="214" rx="11" ry="22" transform="rotate(-60 70 214)" fill="#46b875"/>
        </g>
        <path d="M64 246h54l-8 42H72z" fill="#d9774b"/><rect x="60" y="240" width="62" height="10" rx="4" fill="#c4643a"/>`)))}
      ${layer(2, pop(2, monitor("#f9fdf9", `
        ${chrome("Ready", "#e9f4ec", "#6f8c7a")}
        <circle class="pulse" cx="250" cy="146" r="20" fill="#2f9e5b"/>
        <path d="m240 146 7 7 13-14" stroke="#fff" stroke-width="4.5" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
        <text x="250" y="184" font-size="10" font-weight="800" text-anchor="middle" fill="#173d27" ${FONT}>Ready for review</text>
        <rect x="206" y="191" width="88" height="4" rx="2" fill="#cfe6d4"/>
        <rect x="226" y="200" width="48" height="14" rx="7" fill="#2f9e5b"/>
        <text x="250" y="209.5" font-size="6.5" font-weight="800" text-anchor="middle" fill="#fff" ${FONT}>Review</text>`) + pop(3, keyboard())))}
      ${layer(3, pop(4, `<g class="swing o-t">
        <path d="M310 10v36M354 10v36" stroke="#173d27" stroke-width="2"/>
        <rect x="290" y="44" width="84" height="30" rx="7" fill="#2f9e5b" stroke="#173d27" stroke-width="2.5"/>
        <text x="332" y="64.5" font-size="14" font-weight="900" text-anchor="middle" fill="#fff" letter-spacing="1.5" ${FONT}>READY</text></g>`))}
      ${layer(3, pop(5, prop(`
        <path d="M372 262h44l-4 26h-36z" fill="#7fb6e8"/><path d="M416 266l22-14" stroke="#7fb6e8" stroke-width="6" stroke-linecap="round"/>
        <path d="M378 262c0-16 32-16 32 0" stroke="#5a97d1" stroke-width="4" fill="none"/>
        ${[0, 1, 2].map((i) => `<g class="sway o-b" style="animation-delay:${i * 0.4}s"><path d="M${442 - i * 12} 288v-${18 + i * 6}" stroke="#2f9e5b" stroke-width="2.5"/><circle cx="${442 - i * 12}" cy="${268 - i * 6}" r="5" fill="${["#f28bb3", "#ffd35c", "#f5a3a3"][i]}"/></g>`).join("")}`)))}
      ${layer(4, pop(6, `<g class="bob"><g transform="translate(410 128)"><ellipse class="flap" cx="-6" cy="0" rx="8" ry="11" fill="#f28bb3"/><ellipse class="flap" cx="6" cy="0" rx="8" ry="11" fill="#f5a3c6"/><rect x="-1.5" y="-8" width="3" height="16" rx="1.5" fill="#173d27"/></g></g>`))}`,

    review: () => `
      ${backdrop(`${sparkle(390, 70, 0.7, "#9bb8f5", 0.3)}`)}
      ${pop(0, desk("#c9b08e", "#a88f6c"))}
      ${layer(2, pop(1, prop(`
        <g transform="rotate(-6 92 220)">
          <rect x="56" y="168" width="72" height="100" rx="8" fill="#c98a4b"/>
          <rect x="63" y="180" width="58" height="82" rx="3" fill="#fff"/>
          <rect x="78" y="162" width="28" height="14" rx="4" fill="#4a5575"/>
          ${[0, 1, 2, 3].map((i) => `<rect x="69" y="${190 + i * 17}" width="9" height="9" rx="2" fill="none" stroke="#3563d9" stroke-width="1.6"/>${i < 3 ? `<path d="m70.5 ${194.5 + i * 17} 2.5 2.5 4-5" stroke="#2f9e5b" stroke-width="1.8" fill="none" stroke-linecap="round"/>` : ""}<rect x="83" y="${192 + i * 17}" width="${[30, 24, 32, 20][i]}" height="4" rx="2" fill="#d3def5"/>`).join("")}
        </g>`)))}
      ${layer(2, pop(2, monitor("#f9fbff", `
        ${chrome("Changes", "#e9eef9", "#7a88a8")}
        <rect x="156" y="112" width="188" height="12" rx="3" fill="#eef2fb"/>
        <text x="162" y="120.5" font-size="6.5" font-weight="700" fill="#16264d" ${MONO}>src/app.ts</text>
        <text x="338" y="120.5" font-size="6.5" font-weight="700" text-anchor="end" fill="#2f9e5b" ${MONO}>+42 <tspan fill="#d9534f">−7</tspan></text>
        ${["c", "d", "a", "a", "c", "d", "a", "c"].map((t, i) => {
          const y = 128 + i * 11;
          const bg = t === "a" ? "#dcf4e3" : t === "d" ? "#fde4e4" : "none";
          const fg = t === "a" ? "#8fd3a4" : t === "d" ? "#eaa5a5" : "#dde3ef";
          return `<rect x="156" y="${y}" width="188" height="10" fill="${bg}"/><text x="160" y="${y + 7.5}" font-size="7" font-weight="700" fill="${t === "a" ? "#2f9e5b" : "#d9534f"}" ${MONO}>${t === "a" ? "+" : t === "d" ? "−" : ""}</text><rect x="170" y="${y + 3}" width="${[90, 120, 132, 76, 104, 60, 118, 84][i]}" height="4" rx="2" fill="${fg}"/>`;
        }).join("")}`) + pop(3, keyboard())))}
      ${layer(3, pop(4, prop(`
        <g transform="rotate(-5 404 270)"><rect x="370" y="252" width="68" height="36" rx="2" fill="#fff" stroke="#d3def5"/></g>
        <g transform="rotate(4 404 262)"><rect x="372" y="246" width="66" height="40" rx="2" fill="#fff" stroke="#d3def5"/>${[0, 1, 2].map((i) => `<rect x="380" y="${254 + i * 8}" width="${[46, 38, 50][i]}" height="3" rx="1.5" fill="#d3def5"/>`).join("")}</g>
        <g transform="rotate(-28 360 262)"><rect x="330" y="258" width="46" height="8" rx="2" fill="#ffd35c"/><path d="M376 258l10 4-10 4z" fill="#f2c9a0"/><rect x="326" y="258" width="6" height="8" rx="2" fill="#f28bb3"/></g>`)))}
      ${layer(4, pop(5, `<g class="bob"><rect x="378" y="104" width="54" height="28" rx="10" fill="#3563d9"/><path d="M390 132l-4 10 12-10z" fill="#3563d9"/><text x="405" y="122.5" font-size="12" font-weight="900" text-anchor="middle" fill="#fff" ${FONT}>+42</text></g>`))}
      ${layer(5, pop(6, `<g class="scan"><g transform="translate(284 150)"><circle r="26" fill="#fff" opacity=".35" stroke="#16264d" stroke-width="7"/><rect x="16" y="14" width="11" height="34" rx="5.5" fill="#16264d" transform="rotate(-45 21 31)"/></g></g>`))}`,

    lab: () => `
      ${backdrop(`${sparkle(170, 50, 0.7, "#b8f35a", 0.2)}${sparkle(410, 190, 0.6, "#8f73ff", 1)}`)}
      ${pop(0, desk("#b9a3d9", "#9a82bf"))}
      ${layer(2, pop(1, mug(78, 262, "#6a47e8", "#b9aede")))}
      ${layer(2, pop(2, monitor("#1b1733", `
        ${chrome("sandbox — zsh", "#2a2447", "#8f84c9")}
        ${[
          ["$", 60, "#e6e0ff"], ["", 110, "#8f84c9"], ["", 86, "#8f84c9"], ["", 124, "#8f84c9"], ["", 0, ""], ["✓", 70, "#b8f35a"], ["$", 0, ""],
        ].map(([sym, w, c], i) => {
          const y = 118 + i * 13;
          return `${sym ? `<text x="158" y="${y + 6}" font-size="8" font-weight="700" fill="#b8f35a" ${MONO}>${sym}</text>` : ""}${w ? `<rect class="type" style="animation-delay:${i * 0.45}s" x="168" y="${y}" width="${w}" height="6" rx="2" fill="${c}"/>` : ""}`;
        }).join("")}
        <rect class="blink" x="168" y="196" width="6" height="9" fill="#b8f35a"/>`) + pop(3, keyboard("#3a3355", "#5b5280"))))}
      ${layer(3, pop(4, prop(`
        <path d="M384 256h40l-5 32h-30z" fill="#e0763a"/><rect x="380" y="250" width="48" height="9" rx="3" fill="#c4643a"/>
        <rect x="394" y="196" width="20" height="58" rx="10" fill="#4caf6e"/>
        <path d="M394 226h-8a6 6 0 0 1-6-6v-10" stroke="#4caf6e" stroke-width="10" fill="none" stroke-linecap="round"/>
        <path d="M414 218h7a6 6 0 0 0 6-6v-8" stroke="#4caf6e" stroke-width="10" fill="none" stroke-linecap="round"/>
        <circle cx="404" cy="194" r="5" fill="#f28bb3"/>`)))}
      ${layer(4, pop(5, `<g class="bob"><rect x="92" y="96" width="62" height="36" rx="11" fill="#6a47e8"/><text x="123" y="119.5" font-size="15" font-weight="900" text-anchor="middle" fill="#fff" ${MONO}>&lt;/&gt;</text></g>`))}
      ${layer(4, pop(6, `<g class="bob" style="animation-delay:-1.4s"><circle cx="394" cy="94" r="24" fill="#b8f35a"/><text x="394" y="100" font-size="15" font-weight="900" text-anchor="middle" fill="#251a55" ${MONO}>$_</text></g>`))}`,

    studio: () => `
      ${backdrop(`${sparkle(142, 64, 0.8, "#ffb3c7", 0.4)}${sparkle(420, 196, 0.6, "#cc3a6d", 1.2)}`)}
      ${layer(1, pop(1, `<path d="M96 14q144 40 300 0" stroke="#4a1830" stroke-width="2" fill="none"/>
        ${[[128, 26, -8, "#ffd35c"], [322, 30, 6, "#7fb6e8"], [382, 18, -4, "#9bd8a6"]].map(([x, y, r, c], i) => `
          <g class="swing o-t" style="animation-delay:${-i * 0.9}s"><g transform="rotate(${r} ${x} ${y})">
            <rect x="${x - 16}" y="${y}" width="32" height="38" rx="2" fill="#fff" stroke="#f3d3de"/>
            <rect x="${x - 12}" y="${y + 4}" width="24" height="22" fill="${c}"/>
            <path d="M${x - 12} ${y + 26}l8-9 6 6 4-4 6 7z" fill="#fff" opacity=".7"/>
            <rect x="${x - 3}" y="${y - 5}" width="6" height="9" rx="1.5" fill="#cc3a6d"/></g></g>`).join("")}`))}
      ${pop(0, desk("#e3b9c6", "#c998a8"))}
      ${layer(2, pop(2, prop(`
        <path d="M84 206 60 288M84 206l24 82M84 206v82" stroke="#4a1830" stroke-width="3.5" stroke-linecap="round"/>
        <rect x="56" y="170" width="58" height="40" rx="8" fill="#4a1830"/>
        <rect x="66" y="162" width="20" height="10" rx="3" fill="#4a1830"/>
        <circle cx="88" cy="190" r="14" fill="#2b0f1d" stroke="#ffb3c7" stroke-width="3"/>
        <circle cx="88" cy="190" r="6" fill="#7fb6e8"/><circle cx="85" cy="187" r="2" fill="#fff"/>
        <rect x="100" y="176" width="9" height="6" rx="2" fill="#ffd35c"/>
        <circle class="camflash" cx="104" cy="170" r="16" fill="#fff8d6"/>`)))}
      ${layer(2, pop(3, monitor("#fffafc", `
        ${chrome("localhost:5173", "#fbe6ee", "#a87088")}
        <rect x="148" y="108" width="204" height="18" fill="#cc3a6d"/>
        <text x="156" y="120" font-size="7.5" font-weight="900" fill="#fff" ${FONT}>Sprout</text>
        ${[0, 1, 2].map((i) => `<rect x="${272 + i * 22}" y="115" width="16" height="3" rx="1.5" fill="#ffd3e0"/>`).join("")}
        <rect x="158" y="134" width="84" height="8" rx="3" fill="#4a1830"/>
        <rect x="158" y="146" width="68" height="4" rx="2" fill="#e6c2cf"/><rect x="158" y="153" width="76" height="4" rx="2" fill="#e6c2cf"/>
        <rect x="158" y="162" width="36" height="12" rx="6" fill="#cc3a6d"/>
        <rect x="256" y="132" width="86" height="46" rx="5" fill="#9bd8a6"/>
        <path d="M256 178l24-22 16 14 12-9 34 17z" fill="#46b875"/><circle cx="326" cy="144" r="6" fill="#ffd35c"/>
        ${[0, 1, 2].map((i) => `<rect x="${158 + i * 62}" y="186" width="56" height="28" rx="4" fill="#fbe6ee"/>`).join("")}`) + pop(4, keyboard())))}
      ${layer(3, pop(5, prop(`
        <g transform="rotate(-10 400 262)"><rect x="378" y="236" width="46" height="52" rx="3" fill="#fff" stroke="#f3d3de"/><rect x="383" y="241" width="36" height="32" fill="#ffb3c7"/><circle cx="394" cy="252" r="5" fill="#fff" opacity=".7"/></g>
        <g transform="rotate(8 418 270)"><rect x="398" y="246" width="44" height="50" rx="3" fill="#fff" stroke="#f3d3de"/><rect x="403" y="251" width="34" height="30" fill="#7fb6e8"/></g>`)))}`,

    night: () => `
      ${backdrop(`
        ${[[150, 70, 1], [190, 40, 0.6], [330, 130, 0.7], [140, 150, 0.5], [390, 170, 0.8], [230, 34, 0.5]].map(([x, y, s], i) => sparkle(x, y, s, "#fff6d6", i * 0.5)).join("")}
        <circle cx="336" cy="70" r="22" fill="#f2c86b"/><circle cx="346" cy="62" r="19" class="blob-fill"/>`)}
      ${layer(1, pop(1, lamp("#7c7fae", null)))}
      ${pop(0, desk("#8a7da8", "#6e628c"))}
      ${layer(2, pop(2, monitor("#23254a", `
        ${chrome("asleep", "#2e3060", "#8487c2")}
        <path d="M244 148a14 14 0 1 0 16 16 11 11 0 0 1-16-16z" fill="#f2c86b"/>
        ${["z", "z", "Z"].map((z, i) => `<text class="zz" style="animation-delay:${i * 0.9}s" x="${272 + i * 10}" y="${150 - i * 10}" font-size="${9 + i * 3}" font-weight="900" fill="#9a9cf0" ${FONT}>${z}</text>`).join("")}
        <text x="250" y="200" font-size="8" font-weight="700" text-anchor="middle" fill="#8487c2" ${FONT}>sandbox asleep</text>`) + pop(3, keyboard("#4a4c7a", "#6b6d9e"))))}
      ${layer(3, pop(4, prop(`<g class="breathe o-b">
        <path d="M372 286c-14 0-16-12-4-12" stroke="#e38d45" stroke-width="7" fill="none" stroke-linecap="round"/>
        <ellipse cx="404" cy="274" rx="36" ry="15" fill="#f0a15c"/>
        <path d="M396 262v24M410 261v26M424 265v18" stroke="#e38d45" stroke-width="4" stroke-linecap="round"/>
        <circle cx="378" cy="268" r="13" fill="#f0a15c"/>
        <path d="M368 260l2-12 8 8zM380 256l8-8 1 12z" fill="#f0a15c"/>
        <path d="M371 269q3 3 6 0M381 269q3 3 6 0" stroke="#5b3a22" stroke-width="1.6" fill="none" stroke-linecap="round"/>
        <circle cx="379" cy="274" r="1.6" fill="#e07a7a"/></g>`)))}
      ${layer(4, pop(5, `<g class="zz-big">${["z", "Z"].map((z, i) => `<text class="zz" style="animation-delay:${0.6 + i * 1.2}s" x="${360 + i * 12}" y="${244 - i * 12}" font-size="${12 + i * 5}" font-weight="900" fill="#8a87f0" ${FONT}>${z}</text>`).join("")}</g>`))}`,
  };

  // ---------------------------------------------------------------- state
  const root = document.documentElement;
  let name = null, autoName = "desk", override = null;
  let mode = matchMedia("(prefers-reduced-motion: reduce)").matches ? "calm" : "full";
  let lines = 0;

  const mounts = () => document.querySelectorAll(".scene-mount");

  function render() {
    const s = SCENES[name];
    root.dataset.scene = name;
    const svg = `<svg class="scene scene-${name}" viewBox="0 0 480 360" aria-hidden="true">${BUILD[name]()}</svg>`;
    mounts().forEach((m) => { m.innerHTML = svg; });
    document.querySelectorAll("[data-scene-num]").forEach((el) => { el.textContent = s.num; });
    document.querySelectorAll("[data-scene-name]").forEach((el) => { el.textContent = s.name; });
    document.querySelectorAll("[data-scene-mood]").forEach((el) => { el.textContent = s.mood; });
    document.querySelectorAll(".scene-dot").forEach((d) => d.setAttribute("aria-pressed", String(d.dataset.scene === name)));
    applyLines();
  }

  function go(n) {
    if (n === name) return;
    name = n;
    render();
  }

  function applyLines() {
    document.querySelectorAll(".tline").forEach((el) => el.classList.toggle("on", +el.dataset.line < lines));
  }

  function flash(cls, ms) {
    document.querySelectorAll(".scene").forEach((svg) => {
      svg.classList.remove(cls);
      void svg.getBoundingClientRect();
      svg.classList.add(cls);
      setTimeout(() => svg.classList.remove(cls), ms);
    });
  }

  // ---------------------------------------------------------------- confetti
  const layerEl = document.createElement("div");
  layerEl.className = "confetti";
  document.body.append(layerEl);

  const palette = () => {
    const cs = getComputedStyle(root);
    return [cs.getPropertyValue("--accent").trim(), cs.getPropertyValue("--accent-2").trim(), "#ffd35c", "#f28bb3", "#7fb6e8"].filter(Boolean);
  };
  const rand = (a, b) => a + Math.random() * (b - a);

  function burst(x, y, { count = 14, hue, spread = 3, gravity = 1 } = {}) {
    if (mode !== "full") return;
    const colors = hue == null ? palette() : [`hsl(${hue} 62% 48%)`, `hsl(${hue} 70% 62%)`];
    for (let i = 0; i < count; i++) {
      const el = document.createElement("i");
      const round = Math.random() < 0.4;
      el.style.cssText = `left:${x}px;top:${y}px;width:${round ? 8 : rand(6, 10)}px;height:${round ? 8 : rand(10, 14)}px;background:${colors[i % colors.length]};border-radius:${round ? "50%" : "2px"}`;
      layerEl.append(el);
      const a = rand(0, Math.PI * 2), v = spread * rand(18, 44);
      const dx = Math.cos(a) * v, dy = Math.sin(a) * v - spread * 14;
      const r = rand(-400, 400);
      el.animate([
        { transform: "translate(-50%,-50%) rotate(0) scale(.4)", opacity: 1 },
        { transform: `translate(calc(-50% + ${dx}px), calc(-50% + ${dy}px)) rotate(${r * 0.5}deg) scale(1)`, opacity: 1, offset: 0.35 },
        { transform: `translate(calc(-50% + ${dx * 1.3}px), calc(-50% + ${dy + 120 * gravity}px)) rotate(${r}deg) scale(.9)`, opacity: 0 },
      ], { duration: rand(900, 1400), easing: "cubic-bezier(.2,.7,.4,1)" }).onfinish = () => el.remove();
    }
  }

  function shockwave(x, y) {
    if (mode !== "full") return;
    const el = document.createElement("b");
    el.style.cssText = `left:${x}px;top:${y}px`;
    layerEl.append(el);
    el.animate([{ transform: "translate(-50%,-50%) scale(.1)", opacity: 0.6 }, { transform: "translate(-50%,-50%) scale(1)", opacity: 0 }],
      { duration: 700, easing: "cubic-bezier(.2,.7,.3,1)" }).onfinish = () => el.remove();
  }

  // ---------------------------------------------------------------- interaction
  // Scenes lean a little toward the cursor, and props wiggle when clicked.
  let mx = 0, my = 0, queued = false;
  window.addEventListener("mousemove", (e) => {
    if (mode !== "full") return;
    mx = (e.clientX / window.innerWidth) * 2 - 1;
    my = (e.clientY / window.innerHeight) * 2 - 1;
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      mounts().forEach((m) => { m.style.setProperty("--mx", mx.toFixed(3)); m.style.setProperty("--my", my.toFixed(3)); });
    });
  }, { passive: true });

  document.addEventListener("click", (e) => {
    const p = e.target.closest?.(".scene .prop");
    if (!p) return;
    p.classList.remove("wiggle");
    void p.getBoundingClientRect();
    p.classList.add("wiggle");
    burst(e.clientX, e.clientY, { count: 8, spread: 2 });
  });

  // Scene picker (sidebar dots).
  const dots = document.getElementById("scene-dots");
  if (dots) {
    dots.innerHTML = ORDER.map((k) => `<button type="button" class="scene-dot" data-scene="${k}" style="--c:${SCENES[k].dot}" title="${SCENES[k].num} ${SCENES[k].name}" aria-pressed="false"></button>`).join("");
    dots.addEventListener("click", (e) => {
      const b = e.target.closest(".scene-dot");
      if (b) { override = b.dataset.scene; go(override); }
    });
  }

  window.World = {
    SCENES,
    /** Follow app state. A manual pick holds until the state changes. */
    set(n) {
      if (!SCENES[n]) return;
      if (n !== autoName) { autoName = n; override = null; }
      go(override || autoName);
    },
    cycle() { override = ORDER[(ORDER.indexOf(name) + 1) % ORDER.length]; go(override); },
    current: () => name,
    burst,
    shockwave,
    spark(el, kind = "info", count = 14) {
      if (!el) return;
      const r = el.getBoundingClientRect();
      burst(r.left + r.width / 2, r.top + r.height / 2, { count, hue: kind === "ok" ? 145 : kind === "fail" ? 2 : undefined });
    },
    /** A keystroke: the keyboard in the scene clicks. */
    kick() { flash("tap", 120); },
    /** Something happened in the agent's run: the screen blinks. */
    ping() { flash("ping", 600); },
    /** How much of the task is written (0..1): fills the lines on the desk's screen. */
    charge(v) {
      const n = Math.min(5, Math.ceil(Math.max(0, v) * 10));
      if (n !== lines) { lines = n; applyLines(); }
    },
    /** Launch a task. */
    warp() {
      const b = document.getElementById("start-btn");
      if (b) { const r = b.getBoundingClientRect(); burst(r.left + r.width / 2, r.top, { count: 30, spread: 4 }); }
    },
    /** Confetti from the top, e.g. when a pull request opens. */
    celebrate() {
      if (mode !== "full") return;
      for (let i = 0; i < 5; i++) {
        setTimeout(() => burst(rand(window.innerWidth * 0.3, window.innerWidth * 0.9), rand(80, 260), { count: 26, spread: 4.5 }), i * 180);
      }
    },
    setMode(m) {
      if (!["full", "calm", "off"].includes(m)) return;
      mode = m;
      root.dataset.motion = m;
      if (m !== "full") mounts().forEach((el) => { el.style.setProperty("--mx", 0); el.style.setProperty("--my", 0); });
    },
    mode: () => mode,
  };

  root.dataset.motion = mode;
  go("desk");
})();
