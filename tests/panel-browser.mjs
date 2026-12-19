// End to end test of the live panel. tests/panel-host.js stands in for ChatGPT,
// and every tool call reaches a real Fontcel server on a temporary home.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import {
  Client,
  StreamableHTTPClientTransport,
} from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";

const root = fileURLToPath(new URL("../", import.meta.url));
const command = path.join(
  root,
  ".venv",
  process.platform === "win32" ? "Scripts/fontcel.exe" : "bin/fontcel",
);
const SLOWEST_LETTER_MS = 3000;
const CAPS = "Caps agent";
const LOWERCASE = "Lowercase agent";

/** Block letters as x, y, width, height. */
const SHAPES = {
  E: [
    [70, 0, 90, 700],
    [70, 610, 380, 90],
    [70, 310, 340, 84],
    [70, 0, 380, 90],
  ],
  F: [
    [70, 0, 90, 700],
    [70, 610, 380, 90],
    [70, 310, 330, 84],
  ],
  H: [
    [70, 0, 90, 700],
    [460, 0, 90, 700],
    [70, 310, 480, 84],
  ],
  I: [[70, 0, 90, 700]],
  L: [
    [70, 0, 90, 700],
    [70, 0, 360, 90],
  ],
  T: [
    [235, 0, 90, 700],
    [40, 610, 480, 90],
  ],
  h: [
    [70, 0, 80, 700],
    [380, 0, 80, 500],
    [70, 420, 390, 80],
  ],
  i: [
    [70, 0, 80, 500],
    [70, 600, 80, 90],
  ],
  l: [[70, 0, 80, 700]],
  n: [
    [70, 0, 80, 500],
    [380, 0, 80, 500],
    [70, 420, 390, 80],
  ],
  r: [
    [70, 0, 80, 500],
    [70, 420, 250, 80],
  ],
  u: [
    [70, 0, 80, 500],
    [380, 0, 80, 500],
    [70, 0, 390, 80],
  ],
};

const cleanups = [];
const problems = [];
const failures = [];
const servers = new Map();
const letterDelays = [];
const asked = [];

async function scenario(name, run) {
  const started = Date.now();
  try {
    await run();
    console.log(`ok    ${name} (${Date.now() - started} ms)`);
  } catch (error) {
    failures.push(name);
    console.log(`FAIL  ${name}\n      ${error.message}`);
  }
}

async function until(check, what, timeout = 6000) {
  const end = Date.now() + timeout;
  for (;;) {
    const value = await check();
    if (value) return value;
    assert.ok(Date.now() < end, `Waited ${timeout} ms for ${what}`);
    await delay(40);
  }
}

async function newHome() {
  const home = await mkdtemp(path.join(tmpdir(), "fontcel-panel-"));
  cleanups.push(() => rm(home, { recursive: true, force: true }));
  return home;
}

function environment(home, panel) {
  const env = { ...process.env, FONTCEL_HOME: home, FONTCEL_PANEL: "1" };
  if (!panel) delete env.FONTCEL_PANEL;
  return env;
}

async function connect(transport, mode) {
  const client = new Client(
    { name: "Fontcel panel test", version: "1" },
    { versionNegotiation: { mode } },
  );
  await client.connect(transport);
  cleanups.unshift(() => client.close().catch(() => {}));
  assert.equal(
    client.getProtocolEra(),
    mode === "legacy" ? "legacy" : "modern",
  );
  return client;
}

/** Reads the whole reply, because the server waits for that before it stops. */
async function get(url) {
  const reply = await fetch(url);
  await reply.text();
  return reply;
}

/** A Fontcel process of its own, spoken to over stdio. */
const stdioServer = (home, { panel = true } = {}) =>
  connect(
    new StdioClientTransport({
      command,
      args: ["stdio"],
      env: environment(home, panel),
      stderr: "inherit",
    }),
    "legacy",
  );

/** The local browser server, with a client for its /mcp endpoint. */
async function browserServer(home, { panel = true } = {}) {
  const probe = createServer().listen(0, "127.0.0.1");
  await once(probe, "listening");
  const { port } = probe.address();
  await new Promise((resolve) => probe.close(resolve));
  const base = `http://127.0.0.1:${port}`;
  const server = spawn(command, ["browser", "--port", String(port)], {
    cwd: root,
    env: environment(home, panel),
    stdio: ["ignore", "ignore", "inherit"],
  });
  const stopped = once(server, "exit");
  cleanups.unshift(async () => {
    server.kill();
    const stuck = setTimeout(() => server.kill("SIGKILL"), 5000);
    await stopped;
    clearTimeout(stuck);
  });
  await until(
    () =>
      get(base)
        .then((reply) => reply.ok)
        .catch(() => false),
    "the browser server",
    10000,
  );
  return {
    base,
    client: await connect(
      new StreamableHTTPClientTransport(new URL("/mcp", base)),
      "auto",
    ),
  };
}

/** One author working through one connection, as part of one conversation. */
function agentOn(client, author, session) {
  const call = (name, args) =>
    client.callTool({
      name,
      arguments: args,
      _meta: session && { "openai/session": session },
    });
  const ok = async (name, args) => {
    const reply = await call(name, args);
    assert.ok(!reply.isError, reply.content?.[0]?.text);
    return reply.structuredContent;
  };
  return {
    call,
    ok,
    async create(name, first_character) {
      const { project_id } = await ok("manage_project", {
        action: "create",
        name,
        first_character,
      });
      return { id: project_id, name, revision: 0 };
    },
    /** Saves one letter and returns the time the reply arrived. */
    async draw(project, char, { label = `Draw ${char}`, heavier = 0 } = {}) {
      const rects = SHAPES[char].map(
        ([x, y, w, h], i) => `g.rect(${x}, ${y}, ${i ? w : w + heavier}, ${h})`,
      );
      const { revision } = await ok("run_glyph_script", {
        project_id: project.id,
        expected_revision: project.revision,
        label,
        author,
        script: [
          `g = font.glyph("${char}", advance=620, clear=True)`,
          ...rects,
          rects.length > 1 ? 'g.boolean("remove_overlap")' : "",
        ].join("\n"),
      });
      const at = Date.now();
      project.revision = Math.max(project.revision, revision);
      return at;
    },
  };
}

/** Runs in every frame and notes when letters and the word Forma appear. */
function watchPanel() {
  window.panelWatch = { stage: [], forma: [] };
  const shown = (node) => {
    const parent = node.parentElement;
    if (!parent || parent.closest("script, style")) return false;
    const option = parent.closest("option");
    if (option)
      return option.selected && option.closest("select")?.checkVisibility();
    return parent.checkVisibility();
  };
  const hasInk = (svg) =>
    [...svg.querySelectorAll("path")].some((item) => {
      const { width, height } = item.getBBox();
      return width > 10 && height > 10;
    });
  const look = () => {
    const at = Date.now();
    const { stage, forma } = window.panelWatch;
    const svg = document.querySelector(
      'svg[role="img"][aria-label^="Drawing of "]',
    );
    const label = svg?.getAttribute("aria-label").slice(11) ?? null;
    if (label !== (stage.at(-1)?.label ?? null))
      stage.push({ label, at, inked: null });
    if (svg && !stage.at(-1).inked && hasInk(svg)) stage.at(-1).inked = at;
    const walker = document.createTreeWalker(document, NodeFilter.SHOW_TEXT);
    while (walker.nextNode())
      if (/forma\b/i.test(walker.currentNode.data) && shown(walker.currentNode))
        forma.push(walker.currentNode.data);
  };
  new MutationObserver(look).observe(document, {
    subtree: true,
    childList: true,
    characterData: true,
    attributes: true,
  });
}

/** The panel's parts, under the names the contract fixes. */
const parts = (frame) => ({
  main: frame.locator('main[aria-label="Fontcel live panel"]'),
  status: frame.locator('[role="status"][aria-label="Agent status"]'),
  stage: frame.locator('svg[role="img"][aria-label^="Drawing of "]'),
  letter: (char) =>
    frame.locator(
      `section[aria-label="Letters"] button[aria-label="Show ${char}"]`,
    ),
  activity: frame.locator('section[aria-label="Activity"] li'),
  follow: frame.getByRole("checkbox", { name: "Follow" }),
  proof: frame.locator('section[aria-label="Live proof"]'),
});

const stageLog = (frame) => frame.evaluate(() => window.panelWatch.stage);
const stageLabel = async (frame) => (await stageLog(frame)).at(-1)?.label;
const stageShape = (frame) =>
  parts(frame)
    .stage.locator("path")
    .evaluateAll((all) => all.map((item) => item.getAttribute("d")).join(" "));

const onStage = (frame, char, timeout = 15000) =>
  until(
    async () => {
      const last = (await stageLog(frame)).at(-1);
      return last?.label === char && last.inked;
    },
    `${char} on the stage`,
    timeout,
  );

async function newest(frame) {
  const items = await parts(frame).activity.evaluateAll((all) =>
    all.slice(0, 1).map((item) => ({
      status: item.dataset.status,
      text: item.innerText,
      count: all.length,
    })),
  );
  return items[0] ?? { status: null, text: "", count: 0 };
}

/** Waits for a new first entry in Activity and returns it once it has ended. */
const nextEntry = (frame, count, what) =>
  until(async () => {
    const entry = await newest(frame);
    return entry.count > count && entry.status !== "running" && entry;
  }, `${what} in Activity`);

async function drawAndTime(agent, project, frame, char, setting) {
  const replied = await agent.draw(project, char);
  const shown = await onStage(frame, char);
  letterDelays.push({ setting, char, ms: shown - replied });
}

/** Keeps what the panels on a page asked for, then closes it. */
async function closeHost(page) {
  asked.push(...(await page.evaluate(() => window.panelRequests)));
  await page.close();
}

const callsPerMinute = (calls) =>
  calls.length > 1
    ? (60000 * (calls.length - 1)) / (calls.at(-1).at - calls[0].at)
    : 0;

let browser;
let hostScript;

async function newPage(viewport, allowed) {
  const page = await browser.newPage({ viewport });
  page.on("pageerror", (error) => problems.push(`page: ${error.message}`));
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(`console: ${message.text()}`);
  });
  page.on("request", (request) => {
    const url = request.url();
    if (/^(https?|wss?):/.test(url) && !(allowed && url.startsWith(allowed)))
      problems.push(`network: ${url}`);
  });
  await page.addInitScript(watchPanel);
  return page;
}

/** A page that plays ChatGPT, with room for several threads side by side. */
async function newHost(width = 1000, height = 800) {
  const page = await newPage({ width, height });
  await page.exposeFunction("forwardToServer", (thread, method, params) => {
    const client = servers.get(thread);
    if (method === "tools/list") return client.listTools(params);
    if (method === "resources/read") return client.readResource(params);
    if (method === "tools/call") return client.callTool(params);
    throw new Error(`The simulated host does not forward ${method}.`);
  });
  await page.setContent(
    '<!doctype html><body style="margin:0;display:flex"></body>',
  );
  await page.addScriptTag({ content: hostScript });
  return page;
}

async function openPanel(page, options) {
  const opened = await page.evaluate(
    (settings) => window.openThreadPanel(settings),
    options,
  );
  const element = await page
    .locator(`iframe[title="Fontcel live in ${options.thread}"]`)
    .elementHandle();
  const frame = await element.contentFrame();
  return { opened, frame };
}

const requestsFrom = async (page, thread) =>
  (await page.evaluate(() => window.panelRequests)).filter(
    (request) => request.thread === thread,
  );

/** Runs in the panel. Lists what runs off the side at the current width. */
function findOverflow() {
  const main = document.querySelector("main");
  const width = document.documentElement.clientWidth;
  const found = [];
  for (const box of [document.documentElement, document.body, main])
    if (box.scrollWidth > box.clientWidth + 1)
      found.push(`${box.tagName} is ${box.scrollWidth} of ${box.clientWidth}`);
  const inScroller = (item) => {
    for (let box = item.parentElement; box && box !== main;) {
      if (/auto|scroll/.test(getComputedStyle(box).overflowX)) return true;
      box = box.parentElement;
    }
    return false;
  };
  for (const item of main.querySelectorAll(
    '[role="status"], svg[role="img"], section, button, li, input',
  )) {
    const { left, right } = item.getBoundingClientRect();
    if ((left < -1 || right > width + 1) && !inScroller(item))
      found.push(
        `${item.getAttribute("aria-label") ?? item.tagName} spans ${left} to ${right}`,
      );
  }
  return found;
}

/** Runs in the panel. Lists what stays under the rects wherever it is scrolled. */
function findCovered(rects) {
  const overlaps = (box) =>
    rects.some(
      (r) =>
        box.left < r.x + r.width - 1 &&
        box.right > r.x + 1 &&
        box.top < r.y + r.height - 1 &&
        box.bottom > r.y + 1,
    );
  const name = (item) =>
    item.getAttribute("aria-label") ?? item.innerText?.slice(0, 30) ?? "input";
  const main = document.querySelector("main");
  const found = [];
  for (const item of main.querySelectorAll('[role="status"], svg[role="img"]'))
    if (overlaps(item.getBoundingClientRect()))
      found.push(`${name(item)}, before scrolling`);
  for (const item of main.querySelectorAll(
    '[role="status"], svg[role="img"], input, button, li, section[aria-label="Live proof"]',
  )) {
    const clear = ["nearest", "start", "center", "end"].some((block) => {
      item.scrollIntoView({ block, behavior: "instant" });
      const box = item.getBoundingClientRect();
      return (
        box.top >= -1 && box.bottom <= window.innerHeight + 1 && !overlaps(box)
      );
    });
    if (!clear) found.push(name(item));
  }
  main.querySelector('[role="status"]').scrollIntoView({ block: "center" });
  return found;
}

const composer = ({ width, height }) => {
  const wide = Math.min(width - 32, 640);
  return {
    x: (width - wide) / 2,
    y: height - 112,
    width: wide,
    height: 96,
  };
};

try {
  const bundle = await Bun.build({
    entrypoints: [path.join(root, "tests/panel-host.js")],
    target: "browser",
    format: "iife",
  });
  assert.ok(bundle.success, bundle.logs.map(String).join("\n"));
  hostScript = await bundle.outputs[0].text();
  browser = await chromium.launch();

  // A panel nobody works in, left open for the whole run to count idle calls
  const quietHost = await newHost();
  servers.set("quiet", await stdioServer(await newHome()));
  await scenario("a quiet studio opens", async () => {
    await openPanel(quietHost, { thread: "quiet", session: "conv-quiet" });
  });

  // 1. One conversation, with the agent and the panel on the same server
  const host = await newHost();
  const server = await stdioServer(await newHome());
  servers.set("solo", server);
  const caps = agentOn(server, CAPS, "conv-solo");
  let solo;
  let project;
  let busyFrom;
  let lastAction;
  let pickedAt;

  await scenario(
    "the entrypoint and its page carry what ChatGPT reads",
    async () => {
      const { tools } = await server.listTools();
      const named = (name) => tools.find((tool) => tool.name === name);
      assert.deepEqual(named("live_panel")?._meta, {
        ui: {
          resourceUri: "ui://fontcel/panel.html",
          visibility: ["model", "app"],
        },
        "openai/ui": { entrypoints: [{ type: "thread" }] },
      });
      assert.equal(named("live_panel").title, "Fontcel live");
      assert.deepEqual(named("panel_state")?._meta, {
        ui: { resourceUri: "ui://fontcel/panel.html", visibility: ["app"] },
      });
      for (const name of ["live_panel", "panel_state"])
        assert.equal(named(name).annotations?.readOnlyHint, true);
      const { contents } = await server.readResource({
        uri: "ui://fontcel/panel.html",
      });
      assert.deepEqual(contents[0]._meta?.["openai/ui"], {
        availableDisplayModes: ["fullscreen"],
        preferredDisplayMode: "fullscreen",
      });
    },
  );

  await scenario("a fresh studio waits and never shows Forma", async () => {
    const { opened, frame } = await openPanel(host, {
      thread: "solo",
      session: "conv-solo",
      resultDelay: 700,
    });
    solo = frame;
    assert.equal(opened.view, "panel");
    assert.equal(opened.matched_by, "none");
    await parts(solo).main.waitFor();
    await parts(solo).status.waitFor();
    await solo.getByText("Waiting for the first letter").first().waitFor();
    await delay(2500);
    assert.ok(
      await solo.getByText("Waiting for the first letter").first().isVisible(),
    );
    assert.equal(await parts(solo).stage.count(), 0);
    assert.equal(await parts(solo).activity.count(), 0);
    assert.equal(await solo.title(), "Fontcel");
    assert.deepEqual(await solo.evaluate(() => window.panelWatch.forma), []);
  });

  await scenario("the stage moves to each letter as it is saved", async () => {
    project = await caps.create("Live Demo", "E");
    busyFrom = Date.now();
    const order = ["E", "H", "I", "n", "L", "i", "F", "u", "r", "T"];
    for (const [i, char] of order.entries()) {
      await drawAndTime(caps, project, solo, char, "same server");
      await delay((i * 370) % 1300);
    }
    const labels = (await stageLog(solo))
      .map(({ label }) => label)
      .filter(Boolean);
    assert.deepEqual(labels, order);
    assert.equal(await solo.title(), "Live Demo");
    for (const char of order)
      assert.equal(await parts(solo).letter(char).count(), 1, `Show ${char}`);
    assert.equal(
      await parts(solo).letter("T").getAttribute("aria-current"),
      "true",
    );
    assert.equal(
      await parts(solo).letter("T").getAttribute("data-fresh"),
      "true",
    );
    assert.equal(await parts(solo).follow.isChecked(), true);
    assert.ok(await parts(solo).proof.isVisible());
    assert.deepEqual(await solo.evaluate(() => window.panelWatch.forma), []);
  });

  await scenario("a redrawn letter changes on the stage", async () => {
    await caps.draw(project, "E", { heavier: 20 });
    await onStage(solo, "E");
    await delay(1000);
    const before = await stageShape(solo);
    await caps.draw(project, "E", { heavier: 60 });
    await until(
      async () => (await stageShape(solo)) !== before,
      "the heavier E",
    );
  });

  await scenario("Activity shows who saved what", async () => {
    const { count } = await newest(solo);
    await caps.draw(project, "T", { label: "rough blocks" });
    const entry = await nextEntry(solo, count, "the save");
    assert.equal(entry.status, "done");
    assert.ok(entry.text.includes(CAPS), entry.text);
    assert.ok(entry.text.includes("rough blocks"), entry.text);
    const rest = entry.text.replace(CAPS, "").replace("rough blocks", "");
    assert.ok(rest.includes("T"), `No letter in: ${entry.text}`);
  });

  await scenario("looks and checks show as done", async () => {
    for (const [name, args] of [
      ["render_specimen", { mode: "review" }],
      ["critique_family", {}],
    ]) {
      const { count } = await newest(solo);
      await caps.ok(name, { project_id: project.id, ...args });
      const entry = await nextEntry(solo, count, name);
      assert.equal(entry.status, "done");
      assert.ok(entry.text.trim(), `${name} has no text`);
      assert.doesNotMatch(entry.text, /null|undefined|NaN/);
    }
  });

  await scenario("a dry run shows as done and saves nothing", async () => {
    const { count } = await newest(solo);
    await caps.ok("run_glyph_script", {
      project_id: project.id,
      expected_revision: project.revision,
      label: "Try a Z",
      author: CAPS,
      dry_run: true,
      script: 'font.glyph("Z", advance=600).rect(60, 0, 400, 90)',
    });
    const entry = await nextEntry(solo, count, "the dry run");
    assert.equal(entry.status, "done");
    assert.ok(entry.text.includes("Try a Z"), entry.text);
    await delay(1200);
    assert.equal(await parts(solo).letter("Z").count(), 0);
    assert.ok(SHAPES[await stageLabel(solo)], "The stage lost its letter");
    assert.doesNotMatch(
      (await newest(solo)).text,
      /[0-9a-f]{32}/,
      "Activity shows a raw glyph id",
    );
  });

  await scenario("a failed call shows as failed", async () => {
    const { count } = await newest(solo);
    const reply = await caps.call("apply_edit", {
      project_id: project.id,
      expected_revision: project.revision,
      label: "Remove a missing letter",
      author: CAPS,
      operations: [{ op: "remove_glyph", glyph: "missing" }],
    });
    assert.ok(reply.isError);
    const entry = await nextEntry(solo, count, "the failed call");
    assert.equal(entry.status, "failed");
    assert.ok(entry.text.includes("Remove a missing letter"), entry.text);
    assert.ok(entry.text.includes(CAPS), entry.text);
  });

  await scenario("a slow call shows as running, then as done", async () => {
    const slow = caps.ok("run_glyph_script", {
      project_id: project.id,
      expected_revision: project.revision,
      label: "Slow and careful",
      author: CAPS,
      script: [
        "x = 0",
        "for n in range(3):",
        "    for i in range(130000):",
        "        x = x + i",
        'font.glyph("I", advance=240, clear=True).rect(70, 0, 100, 700)',
      ].join("\n"),
    });
    const entry = parts(solo).activity.filter({ hasText: "Slow and careful" });
    const statuses = [];
    await until(
      async () => {
        for (const item of await entry.all())
          statuses.push(await item.getAttribute("data-status"));
        return ["done", "failed"].includes(statuses.at(-1));
      },
      "the slow call to end",
      15000,
    );
    project.revision = (await slow).revision;
    assert.deepEqual([...new Set(statuses)], ["running", "done"]);
    assert.equal(await entry.count(), 1, "One call made two entries");
  });

  await scenario(
    "picking a letter stops Follow until it is on again",
    async () => {
      pickedAt = Date.now();
      await parts(solo).letter("H").click();
      await onStage(solo, "H");
      assert.equal(await parts(solo).follow.isChecked(), false);
      assert.equal(
        await parts(solo).letter("H").getAttribute("aria-current"),
        "true",
      );
      await caps.draw(project, "h");
      await parts(solo).letter("h").waitFor({ timeout: 6000 });
      await delay(1500);
      assert.equal(await stageLabel(solo), "H");
      await parts(solo).follow.check();
      await onStage(solo, "h", 3000);
      await caps.draw(project, "l");
      await onStage(solo, "l", 4000);
      lastAction = Date.now();
    },
  );

  await scenario("it stays under 130 calls a minute while busy", async () => {
    const calls = (await requestsFrom(host, "solo")).filter(
      ({ at }) => at > busyFrom && at < lastAction,
    );
    const rate = callsPerMinute(calls);
    console.log(
      `      busy: ${calls.length} calls, ${rate.toFixed(1)} a minute`,
    );
    assert.ok(calls.length > 20 && rate < 130, `${rate} calls a minute`);
  });

  await scenario(
    "nothing runs off the side or under the composer",
    async () => {
      const found = [];
      for (const size of [
        { width: 360, height: 640 },
        { width: 480, height: 760 },
        { width: 900, height: 760 },
      ]) {
        const bar = composer(size);
        const set = (change) =>
          host.evaluate(
            (value) => window.changeHostContext("solo", value),
            change,
          );
        const record = (kind, list) =>
          found.push(...list.map((text) => `${size.width} ${kind}: ${text}`));
        await set({ containerDimensions: size });
        await delay(400);
        record("overflow", await solo.evaluate(findOverflow));
        await set({ "openai/occludingRects": [bar] });
        await delay(400);
        record("overflow with composer", await solo.evaluate(findOverflow));
        const stage = await parts(solo).stage.boundingBox();
        if (Math.min(stage.width, stage.height) < 100)
          found.push(`${size.width}: stage ${stage.width} by ${stage.height}`);
        if (process.env.FONTCEL_SCREENSHOT)
          await host.locator("iframe").screenshot({
            path: process.env.FONTCEL_SCREENSHOT.replace(
              /(\.png)?$/,
              `-${size.width}.png`,
            ),
          });
        record("composer", await solo.evaluate(findCovered, [bar]));
        await set({
          "openai/occludingRects": [],
          safeAreaInsets: { top: 24, right: 0, bottom: 34, left: 0 },
        });
        await delay(400);
        record(
          "safe area",
          await solo.evaluate(findCovered, [
            { x: 0, y: 0, width: size.width, height: 24 },
            { x: 0, y: size.height - 34, width: size.width, height: 34 },
          ]),
        );
        await set({ safeAreaInsets: { top: 0, right: 0, bottom: 0, left: 0 } });
      }
      assert.deepEqual(found, []);
    },
  );

  await scenario("a hidden panel stops asking, then catches up", async () => {
    const show = (state) =>
      solo.evaluate((value) => {
        Object.defineProperties(document, {
          visibilityState: { value, configurable: true },
          hidden: { value: value === "hidden", configurable: true },
        });
        document.dispatchEvent(new Event("visibilitychange"));
      }, state);
    await show("hidden");
    await delay(700);
    const before = (await requestsFrom(host, "solo")).length;
    await caps.draw(project, "n", { heavier: 30 });
    await delay(2500);
    assert.equal((await requestsFrom(host, "solo")).length, before);
    await show("visible");
    await onStage(solo, "n", 4000);
    lastAction = Date.now();
  });

  // 2. Two conversations on one home, and a host without OpenAI's extras
  await scenario("two threads follow two projects at once", async () => {
    const page = await newHost(1500);
    const shared = await stdioServer(await newHome());
    const upper = agentOn(shared, CAPS, "conv-upper");
    const lower = agentOn(shared, LOWERCASE, "conv-lower");
    const alpha = await upper.create("Alpha Sans", "E");
    const beta = await lower.create("Beta Sans", "n");
    for (const thread of ["upper", "lower", "plain"])
      servers.set(thread, shared);
    const { frame: upperPanel, opened } = await openPanel(page, {
      thread: "upper",
      session: "conv-upper",
    });
    assert.equal(opened.matched_by, "conversation");
    assert.equal(opened.project_id, alpha.id);
    const { frame: lowerPanel } = await openPanel(page, {
      thread: "lower",
      session: "conv-lower",
    });
    for (const [one, two] of [
      ["E", "n"],
      ["H", "u"],
      ["L", "i"],
    ]) {
      await Promise.all([upper.draw(alpha, one), lower.draw(beta, two)]);
      await Promise.all([onStage(upperPanel, one), onStage(lowerPanel, two)]);
    }
    assert.equal(await upperPanel.title(), "Alpha Sans");
    assert.equal(await lowerPanel.title(), "Beta Sans");
    const seen = async (frame) =>
      (await stageLog(frame)).map(({ label }) => label).filter(Boolean);
    assert.deepEqual(await seen(upperPanel), ["E", "H", "L"]);
    assert.deepEqual(await seen(lowerPanel), ["n", "u", "i"]);

    await lower.draw(beta, "r");
    const { frame: plain, opened: plainly } = await openPanel(page, {
      thread: "plain",
      extras: false,
    });
    assert.equal(plainly.matched_by, "recent");
    assert.equal(plainly.project_id, beta.id);
    await parts(plain).letter("r").waitFor();
    assert.equal(await plain.title(), "Beta Sans");
    await closeHost(page);
  });

  // 3. The agents and the panel in processes of their own, sharing the home
  const sharedHome = await newHome();
  const apart = await newHost();
  servers.set("apart", await stdioServer(sharedHome));
  const first = agentOn(await stdioServer(sharedHome), CAPS, "conv-apart");
  const second = agentOn(
    await stdioServer(sharedHome),
    LOWERCASE,
    "conv-apart",
  );
  let panel;
  let team;

  await scenario("it follows an agent in another Fontcel process", async () => {
    team = await first.create("Team Sans", "H");
    panel = (await openPanel(apart, { thread: "apart", session: "conv-apart" }))
      .frame;
    for (const char of ["H", "E", "L", "I"]) {
      await drawAndTime(first, team, panel, char, "other process");
      await delay(250);
    }
  });

  await scenario("two agents draw side by side", async () => {
    for (const [one, two] of [
      ["T", "n"],
      ["F", "i"],
    ]) {
      await Promise.all([first.draw(team, one), second.draw(team, two)]);
      await until(
        async () => [one, two].includes(await stageLabel(panel)),
        `${one} or ${two} on the stage`,
      );
      for (const char of [one, two]) {
        await parts(panel).letter(char).waitFor({ timeout: 6000 });
        assert.equal(
          await parts(panel).letter(char).getAttribute("data-fresh"),
          "true",
        );
      }
    }
    for (const [author, label] of [
      [CAPS, "Draw F"],
      [LOWERCASE, "Draw i"],
    ])
      await parts(panel)
        .activity.filter({ hasText: author })
        .filter({ hasText: label })
        .waitFor({ timeout: 6000 });
  });

  await scenario("it reconnects without a reload", async () => {
    await panel.evaluate(() => (window.sameDocument = true));
    const gone = servers.get("apart");
    process.kill(gone.transport.pid, "SIGKILL");
    const lostAt = Date.now();
    await parts(panel).main.getByText("Reconnecting").first().waitFor();
    await second.draw(team, "u");
    await delay(Math.max(0, lostAt + 6000 - Date.now()));
    const tries = (await requestsFrom(apart, "apart")).filter(
      ({ at }) => at > lostAt,
    );
    assert.ok(tries.length <= 8, `${tries.length} tries in 6 s is no back off`);
    servers.set("apart", await stdioServer(sharedHome));
    const backAt = Date.now();
    await onStage(panel, "u", 20000);
    console.log(
      `      ${tries.length} tries in 6 s away, back ${Date.now() - backAt} ms after the server`,
    );
    await until(
      async () => !(await parts(panel).main.innerText()).match(/reconnecting/i),
      "Reconnecting to go away",
    );
    assert.equal(await panel.evaluate(() => window.sameDocument), true);
  });

  await scenario("it stops asking after teardown", async () => {
    await apart.evaluate(() => window.tearDownThreadPanel("apart"));
    await delay(300);
    const before = (await requestsFrom(apart, "apart")).length;
    await delay(2500);
    const after = (await requestsFrom(apart, "apart")).length;
    assert.equal(after, before, "It kept asking after teardown");
    await apart.evaluate(() => window.removeThreadPanel("apart"));
    assert.equal(await apart.locator("iframe").count(), 0);
  });

  // 4. The panel in a plain browser tab
  let toolsWithPanel;
  await scenario(
    "Claude's model opens it, beside the chat or in it",
    async () => {
      const page = await newHost(1200, 820);
      const shared = await stdioServer(await newHome());
      const agent = agentOn(shared, CAPS);
      for (const thread of ["beside", "within"]) servers.set(thread, shared);
      const open = async (options) => {
        const tool = await page.evaluate(
          (settings) => window.openClaudePanel(settings),
          options,
        );
        assert.equal(tool, "live_panel");
        const element = await page
          .locator(`iframe[title="Fontcel live in ${options.thread}"]`)
          .elementHandle();
        return element.contentFrame();
      };
      const mode = (thread) =>
        page.evaluate((name) => window.panelMode(name), thread);
      const beside = await open({ thread: "beside" });
      await beside.getByText("Waiting for the first letter").first().waitFor();
      await until(
        async () => (await mode("beside")) === "fullscreen",
        "the side panel",
      );
      const within = await open({ thread: "within", sidePanel: false });
      const project = await agent.create("Claude Sans", "H");
      for (const char of ["H", "E"]) {
        await drawAndTime(agent, project, beside, char, "Claude");
        await onStage(within, char);
      }
      const expand = (frame) =>
        frame.getByRole("button", { name: "Expand panel" });
      assert.equal(await expand(beside).count(), 0);
      assert.deepEqual(await beside.evaluate(findOverflow), []);
      assert.equal(
        await parts(beside).main.evaluate(
          (main) => getComputedStyle(main).paddingLeft,
        ),
        "12px",
      );
      assert.equal(await mode("within"), "inline");
      assert.ok((await within.evaluate(() => innerHeight)) >= 600);
      assert.deepEqual(await within.evaluate(findOverflow), []);
      await expand(within).click();
      await until(
        async () => (await mode("within")) === "fullscreen",
        "the larger view",
      );
      await expand(within).waitFor({ state: "detached" });
      await agent.draw(project, "L");
      await onStage(within, "L");
      await closeHost(page);
    },
  );

  await scenario("/panel works in a plain tab", async () => {
    const { base, client } = await browserServer(await newHome());
    toolsWithPanel = (await client.listTools()).tools;
    const [studio, panelPage] = await Promise.all([
      get(base),
      get(`${base}/panel`),
    ]);
    for (const name of [
      "content-type",
      "cache-control",
      "x-content-type-options",
    ])
      assert.equal(panelPage.headers.get(name), studio.headers.get(name), name);
    const page = await newPage({ width: 480, height: 760 }, `${base}/`);
    await page.goto(`${base}/panel`);
    await page.getByText("Waiting for the first letter").first().waitFor();
    const agent = agentOn(client, CAPS);
    const tab = await agent.create("Tab Sans", "E");
    for (const char of ["E", "n", "T"])
      await drawAndTime(agent, tab, page.mainFrame(), char, "plain tab");
    assert.equal(await page.title(), "Tab Sans");
    assert.deepEqual(await page.evaluate(() => window.panelWatch.forma), []);

    const other = await agent.create("Newer Sans", "L");
    await agent.draw(other, "L");
    await until(async () => (await page.title()) === "Newer Sans", "Newer");
    await page.goto(`${base}/panel?project=${tab.id}`);
    await parts(page).letter("T").waitFor();
    await agent.draw(other, "I");
    await delay(1500);
    assert.equal(await page.title(), "Tab Sans", "The pinned project changed");
    await page.close();
  });

  // 5. The switch off
  await scenario("with the switch off nothing is added", async () => {
    const home = await newHome();
    const { base, client } = await browserServer(home, { panel: false });
    const { tools } = await client.listTools();
    const names = tools.map((tool) => tool.name);
    assert.ok(!names.includes("live_panel") && !names.includes("panel_state"));
    if (toolsWithPanel)
      assert.deepEqual(
        tools,
        toolsWithPanel.filter(
          ({ name }) => !/^(live_panel|panel_state)$/.test(name),
        ),
      );
    const { resources } = await client.listResources();
    assert.ok(!resources.some(({ uri }) => uri === "ui://fontcel/panel.html"));
    assert.equal((await get(`${base}/panel`)).status, 404);
    const agent = agentOn(client, CAPS, "conv-off");
    const plain = await agent.create("Plain Sans", "H");
    await agent.draw(plain, "H");
    const page = await newPage({ width: 1280, height: 820 }, `${base}/`);
    await page.goto(`${base}/?project=${plain.id}`);
    await page.getByLabel("Glyph editor for H").waitFor();
    await page.close();
    assert.equal(existsSync(path.join(home, "live.sqlite3")), false);
  });

  // 6. What the panels asked for over the whole run
  await scenario("ages do not tick between changes", async () => {
    const page = await newHost();
    const server = await stdioServer(await newHome());
    servers.set("calm", server);
    const agent = agentOn(server, CAPS, "conv-calm");
    const project = await agent.create("Calm Sans", "H");
    const { frame } = await openPanel(page, {
      thread: "calm",
      session: "conv-calm",
    });
    for (const char of ["H", "E"]) {
      await agent.draw(project, char);
      await onStage(frame, char);
    }
    const ages = parts(frame).activity.locator("time");
    // The headline first names the letter, then settles once the action finishes.
    await parts(frame).status.getByText("Last change just now").waitFor();
    assert.equal(await ages.first().innerText(), "just now");
    const changed = await frame.evaluate(async () => {
      const found = [];
      const watcher = new MutationObserver((all) => {
        for (const { target } of all) found.push(target.textContent);
      });
      watcher.observe(document.body, {
        subtree: true,
        childList: true,
        characterData: true,
      });
      await new Promise((done) => setTimeout(done, 8000));
      watcher.disconnect();
      return found;
    });
    assert.deepEqual(changed, []);
    await agent.draw(project, "L");
    await onStage(frame, "L");
    await ages.first().filter({ hasText: "just now" }).waitFor();
    await closeHost(page);
  });

  await scenario("it stays under 35 calls a minute while idle", async () => {
    assert.ok(lastAction, "No action was drawn");
    await delay(Math.max(0, lastAction + 45000 - Date.now()));
    const after = (await requestsFrom(host, "solo")).filter(
      ({ at }) => at > lastAction + 22000,
    );
    const quiet = await requestsFrom(quietHost, "quiet");
    for (const [name, calls] of [
      ["after the work", after],
      ["never used", quiet.slice(2)],
    ]) {
      const rate = callsPerMinute(calls);
      console.log(
        `      ${name}: ${calls.length} calls, ${rate.toFixed(1)} a minute`,
      );
      assert.ok(calls.length > 5 && rate < 35, `${name}: ${rate} a minute`);
    }
  });

  for (const page of [host, apart, quietHost]) await closeHost(page);
  await scenario("its only tool calls ask for its own state", async () => {
    const tools = asked.filter(({ kind }) => kind === "tool");
    assert.ok(tools.length > 0 && tools.every(({ allowed }) => allowed));
    assert.deepEqual(
      tools.filter(({ name }) => !/^(live_panel|panel_state)$/.test(name)),
      [],
    );
  });

  await scenario("watching adds nothing to the conversation", async () => {
    // Telling the model which letter the user picked is fine. Nothing else is.
    const added = asked.filter(
      ({ kind, thread, at }) =>
        kind !== "tool" &&
        !(kind === "updatemodelcontext" && thread === "solo" && at > pickedAt),
    );
    assert.deepEqual(added, []);
  });

  await scenario("no errors and no request left the page", async () => {
    assert.deepEqual(problems, []);
  });

  console.log("\nTool reply to letter on the stage:");
  for (const { setting, char, ms } of letterDelays)
    console.log(`  ${setting.padEnd(14)} ${char}  ${ms} ms`);
  const sorted = letterDelays.map(({ ms }) => ms).sort((a, b) => a - b);
  console.log(
    `  median ${sorted[Math.floor(sorted.length / 2)]} ms, slowest ${sorted.at(-1)} ms`,
  );
  await scenario("every letter is on the stage within 3 s", async () => {
    assert.ok(sorted.length > 0 && sorted.at(-1) <= SLOWEST_LETTER_MS);
  });

  assert.deepEqual(failures, [], "Some scenarios failed");
  console.log("Fontcel live panel verification passed in a simulated host.");
} finally {
  await browser?.close();
  for (const cleanup of cleanups) await cleanup();
}
