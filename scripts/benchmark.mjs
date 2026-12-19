// bun scripts/benchmark.mjs [local font with H and O]. Uses a disposable studio.
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm, copyFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { readSnapshot } from "../web/mcpClient";
import { chromium } from "playwright";

const home = await mkdtemp(path.join(tmpdir(), "fontcel-bench-"));
const probe = createServer().listen(0, "127.0.0.1");
await once(probe, "listening");
const port = String(probe.address().port);
const base = "http://127.0.0.1:" + port;
await new Promise((resolve) => probe.close(resolve));
const start = performance.now();
const child = spawn(".venv/bin/fontcel", ["browser", "--port", port], {
  env: { ...process.env, FONTCEL_HOME: home },
  stdio: ["ignore", "ignore", "inherit"],
});
const stopped = once(child, "exit");
let browser;
let id = 0;
function log(label, t, bytes, chars) {
  const ms = performance.now() - t;
  const rssKiB = Number(
    execFileSync("ps", ["-o", "rss=", "-p", String(child.pid)], {
      encoding: "utf8",
    }).trim(),
  );
  console.log(
    JSON.stringify({ label, ms: +ms.toFixed(2), bytes, chars, rssKiB }),
  );
}
async function call(label, name, args) {
  const t = performance.now();
  let bytes = 0,
    chars;
  const send = async (payload) => {
    const response = await fetch(base + "/mcp", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json, text/event-stream",
      },
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: ++id,
        method: "tools/call",
        params: { name, arguments: payload },
      }),
    });
    const raw = await response.arrayBuffer();
    const { result, error } = JSON.parse(new TextDecoder().decode(raw));
    assert.ok(
      result && !result.isError,
      error?.message ?? result?.content[0]?.text?.slice(0, 500),
    );
    bytes += raw.byteLength;
    chars = result.content[0]?.text?.length;
    return result.structuredContent;
  };
  const data =
    name === "studio_state" ? await readSnapshot(send, args) : await send(args);
  log(label, t, bytes, chars);
  return data;
}
try {
  for (let i = 0; i < 200; i++) {
    if (
      await fetch(base)
        .then((r) => r.ok)
        .catch(() => false)
    )
      break;
    await delay(20);
  }
  log("start", start);
  browser = await chromium.launch();
  let pid = "forma";
  if (process.argv[2]) {
    const dest = path.join(home, path.basename(process.argv[2]));
    await copyFile(process.argv[2], dest);
    pid = (
      await call("import", "manage_project", { action: "import", path: dest })
    ).project_id;
  }
  const project = { project_id: pid };
  const picks = pid === "forma" ? "an" : "HO";
  const summary = await call("summary", "read_font", project);
  await call("compact", "read_font", { ...project, compact: true });
  console.log(
    JSON.stringify({ glyphs: summary.glyph_count, browser: browser.version() }),
  );
  for (let i = 0; i < 3; i++) {
    await call("glyph", "read_font", { ...project, glyph_id: picks[0] });
    await call("scoped", "read_font", {
      ...project,
      characters: picks + "no",
      pairs: ["AV"],
    });
  }
  for (const cold of [true, false]) {
    const page = await browser.newPage({
      viewport: { width: 1280, height: 820 },
    });
    page.on("pageerror", (err) => console.error(err));

    const t = performance.now();
    await page.goto(base + "/?project=" + pid);
    await page.locator(".glyph-tile.active").waitFor({ timeout: 90000 });
    await page.waitForFunction(() => document.querySelector(".glyph-canvas"));
    const bytes = await page.evaluate(() =>
      performance
        .getEntriesByType("resource")
        .filter((r) => r.name.endsWith("/mcp"))
        .reduce((n, r) => n + r.encodedBodySize, 0),
    );
    log(cold ? "open" : "reopen", t, bytes);
    for (const ch of picks.repeat(2)) {
      const at = performance.now();
      await page
        .locator('[data-glyph-id="' + ch + '"].glyph-tile')
        .first()
        .evaluate((el) => el.click());
      await page
        .locator('[aria-label="Glyph editor for ' + ch + '"]')
        .waitFor();
      await page.evaluate(
        () =>
          new Promise((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      );
      log("pick", at);
    }
    await page.close();
  }
  if (!process.env.BENCH_UI_ONLY) {
    for (let i = 0; i < 2; i++) {
      await call("unchanged", "studio_state", {
        ...project,
        since_sequence: i,
        only_changes: true,
      });
      const res = await call("edit", "apply_edit", {
        ...project,
        label: "Adjust advance",
        expected_revision: i,
        operations: [
          {
            op: "metrics",
            glyph: picks[0],
            advance: summary.units_per_em - 50 + i,
          },
        ],
      });
      assert.equal(res.revision, i + 1);
      const delta = await call("delta", "studio_state", {
        ...project,
        since_sequence: i,
        only_changes: true,
      });
      assert.equal(delta.family.glyphs.length, 1);
      const cmp = await call("compare", "studio_state", {
        ...project,
        preview_projects: [pid, "forma"],
      });
      assert.ok(cmp.previews[0].available, cmp.previews[0].font_build_error);
      await call("review", "render_specimen", { ...project, mode: "review" });
      await call("text", "render_specimen", {
        ...project,
        mode: "text",
        text: picks + "no",
      });
    }
    await call("export", "export_font", project);
    await call("export-warm", "export_font", project);
  }
} finally {
  await browser?.close();
  child.kill("SIGTERM");
  await stopped;
  await rm(home, { recursive: true, force: true });
}
