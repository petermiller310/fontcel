import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readFile, rm } from "node:fs/promises";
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

const root = fileURLToPath(new URL("../", import.meta.url));
const home = await mkdtemp(path.join(tmpdir(), "fontcel-browser-"));

const probe = createServer().listen(0, "127.0.0.1");
await once(probe, "listening");
const { port } = probe.address();
await new Promise((resolve) => probe.close(resolve));
const base = `http://127.0.0.1:${port}`;

const command = path.join(
  root,
  ".venv",
  process.platform === "win32" ? "Scripts/fontcel.exe" : "bin/fontcel",
);
const server = spawn(command, ["browser", "--port", String(port)], {
  cwd: root,
  env: { ...process.env, FONTCEL_HOME: home },
  stdio: ["ignore", "ignore", "inherit"],
});
const stopped = once(server, "exit");
const pkg = JSON.parse(await readFile(path.join(root, "package.json"), "utf8"));
// Exercise the same initialize handshake as older hosts, including the app embed.
const client = new Client(
  { name: "Fontcel browser test", version: pkg.version },
  { versionNegotiation: { mode: "legacy" } },
);
let browser;

async function tool(name, args) {
  const res = await client.callTool({ name, arguments: args });
  assert.ok(!res.isError, res.content?.[0]?.text);
  return res.structuredContent;
}

try {
  for (let tries = 0; tries < 100; tries += 1) {
    const ok = await fetch(base)
      .then((r) => r.ok)
      .catch(() => false);
    if (ok) break;
    await delay(50);
  }

  await client.connect(
    new StreamableHTTPClientTransport(new URL("/mcp", base)),
  );
  assert.equal(client.getNegotiatedProtocolVersion(), "2025-11-25");

  // 1. Seed a parametric project via MCP v2 run_glyph_script
  const { project_id } = await tool("manage_project", {
    action: "create",
    name: "Studio Smoke",
    first_character: "H",
  });
  await tool("run_glyph_script", {
    project_id,
    expected_revision: 0,
    label: "Seed H and O",
    script: `
font.set_metrics(ascender=800, cap_height=700, x_height=500, descender=-200)
h = font.glyph("H", advance=620, clear=True)
h.rect(60, 0, 90, 700)
h.rect(470, 0, 90, 700)
h.rect(60, 310, 500, 78)
h.boolean("remove_overlap")
o = font.glyph("O", advance=680, clear=True)
o.ring(45, -14, 590, 728, stem_x=94, stem_y=80, tension=0.68)
font.set_preview("HOHO")
`,
  });

  // 2. Test standalone browser studio
  browser = await chromium.launch();
  const page = await browser.newPage({
    viewport: { width: 1280, height: 820 },
  });
  const errors = [];
  const consoleWarnings = [];
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error" || msg.type() === "warning")
      consoleWarnings.push(msg.text());
  });

  await page.goto(`${base}/?project=${project_id}`);
  await page.getByLabel("Active project").waitFor();
  await page.getByLabel("Glyph editor for H").waitFor();

  // The logo is redrawn for the top bar, so every edge lands on a whole pixel
  const logo = page.getByRole("img", { name: "Fontcel" });
  assert.equal(await logo.getAttribute("data-cut"), "small");
  const logoBox = await logo.boundingBox();
  for (const edge of Object.values(logoBox))
    assert.equal(edge, Math.round(edge), "Expected the logo on the pixel grid");
  assert.equal(await page.locator(".hairline-letter").count(), 1);
  assert.match(
    (await page.locator('link[rel="icon"]').getAttribute("href")) ?? "",
    /^data:image\/svg/,
  );

  // Every row of the glyph list fills the list
  const gaps = await page.locator(".glyph-row").evaluateAll((rows) =>
    rows.map((row) => {
      const end = row.lastElementChild.getBoundingClientRect().right;
      return Math.abs(end - row.getBoundingClientRect().right);
    }),
  );
  assert.ok(gaps.length > 0 && gaps.every((gap) => gap < 1));

  // The proof fills its line unless the height stops it, and keeps fixed sizes
  const proofSize = () =>
    page
      .getByLabel("Proof text")
      .evaluate((input) => parseFloat(getComputedStyle(input).fontSize));
  assert.ok((await proofSize()) > 64);
  await page.getByRole("button", { name: "28px" }).click();
  assert.equal(await proofSize(), 28);
  await page.getByRole("button", { name: "Fill" }).last().click();

  // Edit proof text and toggle dark polarity
  const proofInput = page.getByLabel("Proof text");
  assert.equal(await proofInput.inputValue(), "HOHO");
  await proofInput.fill("OHHO");
  await proofInput.press("Enter");
  await page.waitForFunction(
    () => document.querySelector(".rev-tag")?.textContent === "r2",
  );
  await page.getByLabel("Switch to dark proof").click();
  await page.getByLabel("Switch to light proof").waitFor();

  // Switch to O glyph and drag a node with real pointer movement
  await page.locator(".glyph-tile", { hasText: "O" }).first().click();
  await page.getByLabel("Glyph editor for O").waitFor();

  const beforeO = (await tool("read_font", { project_id, glyph_id: "O" }))
    .glyph;
  const firstPoint = beforeO.contours[0].points[0];
  const node = page.locator(`[data-node-id="${firstPoint.id}"]`);
  const box = await node.boundingBox();
  assert.ok(box, "Expected visible SVG node");

  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(
    box.x + box.width / 2 + 30,
    box.y + box.height / 2 - 20,
    {
      steps: 4,
    },
  );
  await page.mouse.up();

  await page.waitForFunction(
    () => document.querySelector(".rev-tag")?.textContent !== "r2",
  );
  const afterDrag = (await tool("read_font", { project_id, glyph_id: "O" }))
    .glyph;
  const movedPoint = afterDrag.contours[0].points[0];
  assert.notDeepEqual(
    [movedPoint.x, movedPoint.y],
    [firstPoint.x, firstPoint.y],
  );

  // Undo via toolbar restores exact coordinates
  await page.getByLabel("Undo").click();
  await page.waitForFunction(
    () => document.querySelector(".rev-tag")?.textContent === "r4",
  );
  const afterUndo = (await tool("read_font", { project_id, glyph_id: "O" }))
    .glyph;
  assert.deepEqual(
    [afterUndo.contours[0].points[0].x, afterUndo.contours[0].points[0].y],
    [firstPoint.x, firstPoint.y],
  );

  // Two agents save side by side. The live view names both, follows the newest
  // glyph, and the sidebar marks what is fresh.
  const agentDraws = (char, author, width) =>
    tool("run_glyph_script", {
      project_id,
      expected_revision: 4,
      label: `Draw ${char}`,
      author,
      script: `font.glyph("${char}", advance=600).rect(60, 0, ${width}, 700)`,
    });
  await page.getByLabel("Follow").check();
  await Promise.all([
    agentDraws("I", "Agent caps", 90),
    agentDraws("l", "Agent lowercase", 80),
  ]);
  await page.waitForFunction(
    () => document.querySelector(".rev-tag")?.textContent === "r6",
  );
  const activity = page.getByLabel("Activity");
  await activity.getByText("Agent caps").waitFor();
  await activity.getByText("Agent lowercase").waitFor();
  const followed = await page.locator(".glyph-tile.active").textContent();
  assert.match(followed ?? "", /^[Il]/);
  assert.ok((await page.locator(".glyph-tile.fresh").count()) >= 2);
  if (process.env.FONTCEL_SCREENSHOT)
    await page.screenshot({ path: process.env.FONTCEL_SCREENSHOT });
  await page.locator(".glyph-tile", { hasText: "O" }).first().click();
  assert.equal(await page.getByLabel("Follow").isChecked(), false);

  // Update family name (inside Font info & metrics disclosure) + export OTF via UI button
  await page.getByText("Font info & metrics").click();
  const familyInput = page.getByLabel("Family name");
  await familyInput.fill("Studio Smoke V2");
  await familyInput.blur();
  await page.waitForFunction(
    () => document.querySelector(".rev-tag")?.textContent === "r7",
  );
  assert.equal(
    (await tool("read_font", { project_id })).name,
    "Studio Smoke V2",
  );

  await page.getByRole("button", { name: "OTF" }).click();
  await page.locator(".toast").waitFor();
  const toastText = await page.locator(".toast").textContent();
  assert.ok(
    toastText?.includes(".otf"),
    `Unexpected export toast: ${toastText}`,
  );

  const exported = await tool("export_font", { project_id, format: "otf" });
  assert.equal(
    (await readFile(exported.path)).subarray(0, 4).toString(),
    "OTTO",
  );

  // A weight master adds the weight axis. Its outline matches the server's.
  await tool("apply_edit", {
    project_id,
    expected_revision: 7,
    label: "Add a black master",
    operations: [
      { op: "create_master", id: "black", name: "Black", weight: 900 },
      {
        op: "edit_source",
        source: "black",
        glyph: beforeO.id,
        drawing: {
          advance: 760,
          contours: beforeO.contours.map((contour) => ({
            ...contour,
            points: contour.points.map((p) => ({
              ...p,
              x: p.x * 2,
              incoming: p.incoming && [p.incoming[0] * 2, p.incoming[1]],
              outgoing: p.outgoing && [p.outgoing[0] * 2, p.outgoing[1]],
            })),
          })),
        },
      },
    ],
  });
  const weight = page.getByLabel("Weight", { exact: true });
  await weight.waitFor();
  assert.equal(await page.locator(".ghost-outline").count(), 0);
  await weight.fill("650");
  const ghostBox = await page.locator(".ghost-outline").evaluate((path) => {
    const { x, width } = path.getBBox();
    return { x, width };
  });
  const instance = (
    await tool("read_font", { project_id, characters: "O", weights: [650] })
  ).glyphs[0].weights["650"];
  const left = Math.min(...instance.contours.map((c) => c.bounds[0]));
  const right = Math.max(...instance.contours.map((c) => c.bounds[2]));
  assert.ok(Math.abs(ghostBox.x - left) < 1);
  assert.ok(Math.abs(ghostBox.x + ghostBox.width - right) < 1);
  const exportOptions = await page
    .getByLabel("More export formats")
    .locator("option")
    .allTextContents();
  assert.ok(
    exportOptions.some((t) => t.includes("Variable OTF")),
    `Expected Variable OTF option in export menu, got: ${exportOptions.join(", ")}`,
  );

  // 2b. Verify real manual outline editing: smooth handle lock, Alt-break,
  // direct curve bending, de Casteljau segment split, smooth/corner toggle,
  // line<->curve, keyboard nudge, numeric X/Y, delete, advance drag, punctuation
  // add-glyph, and Pen tool closed contour drawing.
  async function waitNextRev() {
    const before = await page.locator(".rev-tag").textContent();
    return async () => {
      await page.waitForFunction(
        (prev) => document.querySelector(".rev-tag")?.textContent !== prev,
        before,
      );
    };
  }

  // Smooth handle drag preserves collinearity (no kink introduced)
  await weight.fill("400");
  const smoothO = (await tool("read_font", { project_id, glyph_id: "O" }))
    .glyph;
  const smoothPt = smoothO.contours[0].points.find(
    (p) => p.smooth && p.incoming && p.outgoing,
  );
  assert.ok(smoothPt, "Expected smooth point with both handles on O");
  const outHandle = page.locator(`[data-handle-id="${smoothPt.id}:out"]`);
  const outBox = await outHandle.boundingBox();
  assert.ok(outBox, "Expected visible outgoing handle");
  let waitRev = await waitNextRev();
  await page.mouse.move(
    outBox.x + outBox.width / 2,
    outBox.y + outBox.height / 2,
  );
  await page.mouse.down();
  await page.mouse.move(
    outBox.x + outBox.width / 2 + 24,
    outBox.y + outBox.height / 2 - 18,
    { steps: 4 },
  );
  await page.mouse.up();
  await waitRev();
  const afterSmoothDrag = (
    await tool("read_font", { project_id, glyph_id: "O" })
  ).glyph.contours[0].points.find((p) => p.id === smoothPt.id);
  assert.equal(afterSmoothDrag.smooth, true);
  assert.notDeepEqual(afterSmoothDrag.outgoing, smoothPt.outgoing);
  assert.notDeepEqual(afterSmoothDrag.incoming, smoothPt.incoming);
  const v1x = afterSmoothDrag.x - afterSmoothDrag.incoming[0];
  const v1y = afterSmoothDrag.y - afterSmoothDrag.incoming[1];
  const v2x = afterSmoothDrag.outgoing[0] - afterSmoothDrag.x;
  const v2y = afterSmoothDrag.outgoing[1] - afterSmoothDrag.y;
  const cosAngle =
    (v1x * v2x + v1y * v2y) / (Math.hypot(v1x, v1y) * Math.hypot(v2x, v2y));
  const kinkDeg =
    (Math.acos(Math.max(-1, Math.min(1, cosAngle))) * 180) / Math.PI;
  assert.ok(kinkDeg < 3, `Expected collinear smooth handles, got ${kinkDeg}°`);

  // Alt+drag handle breaks smooth lock without moving the opposite handle
  const outBox2 = await outHandle.boundingBox();
  waitRev = await waitNextRev();
  await page.keyboard.down("Alt");
  await page.mouse.move(
    outBox2.x + outBox2.width / 2,
    outBox2.y + outBox2.height / 2,
  );
  await page.mouse.down();
  await page.mouse.move(
    outBox2.x + outBox2.width / 2 - 18,
    outBox2.y + outBox2.height / 2 + 20,
    { steps: 4 },
  );
  await page.mouse.up();
  await page.keyboard.up("Alt");
  await waitRev();
  const afterAltDrag = (
    await tool("read_font", { project_id, glyph_id: "O" })
  ).glyph.contours[0].points.find((p) => p.id === smoothPt.id);
  assert.equal(afterAltDrag.smooth, false);
  assert.deepEqual(afterAltDrag.incoming, afterSmoothDrag.incoming);

  // Double-click node toggles corner back to smooth
  const nodeLoc = page.locator(`[data-node-id="${smoothPt.id}"]`);
  waitRev = await waitNextRev();
  await nodeLoc.dblclick();
  await waitRev();
  const afterDblNode = (
    await tool("read_font", { project_id, glyph_id: "O" })
  ).glyph.contours[0].points.find((p) => p.id === smoothPt.id);
  assert.equal(afterDblNode.smooth, true);

  // Direct curve-segment drag bends a cubic segment on O
  const segO = page.locator(`[data-segment-id="${smoothO.contours[0].id}:0"]`);
  async function segmentMidpoint(locator) {
    return locator.evaluate((el) => {
      const len = el.getTotalLength();
      const pt = el.getPointAtLength(len * 0.5);
      const ctm = el.getScreenCTM();
      return {
        x: pt.x * ctm.a + pt.y * ctm.c + ctm.e,
        y: pt.x * ctm.b + pt.y * ctm.d + ctm.f,
      };
    });
  }
  const segMid = await segmentMidpoint(segO);
  const beforeBend = (await tool("read_font", { project_id, glyph_id: "O" }))
    .glyph.contours[0];
  waitRev = await waitNextRev();
  await page.mouse.move(segMid.x, segMid.y);
  await page.mouse.down();
  await page.mouse.move(segMid.x + 22, segMid.y - 22, { steps: 4 });
  await page.mouse.up();
  await waitRev();
  const afterBend = (await tool("read_font", { project_id, glyph_id: "O" }))
    .glyph.contours[0];
  assert.notDeepEqual(
    afterBend.points[0].outgoing,
    beforeBend.points[0].outgoing,
  );

  // Double-click segment inserts a new point via de Casteljau subdivision
  const segMid2 = await segmentMidpoint(segO);
  waitRev = await waitNextRev();
  await page.mouse.dblclick(segMid2.x, segMid2.y);
  await waitRev();
  const afterSplit = (await tool("read_font", { project_id, glyph_id: "O" }))
    .glyph.contours[0];
  assert.equal(afterSplit.points.length, afterBend.points.length + 1);
  const insertedPt = afterSplit.points[1];
  assert.equal(insertedPt.smooth, true);
  assert.ok(insertedPt.incoming && insertedPt.outgoing);

  // Keyboard Shift+ArrowRight nudges selected point by +10u
  waitRev = await waitNextRev();
  await page.keyboard.press("Shift+ArrowRight");
  await waitRev();
  const afterNudge = (
    await tool("read_font", { project_id, glyph_id: "O" })
  ).glyph.contours[0].points.find((p) => p.id === insertedPt.id);
  assert.equal(afterNudge.x, insertedPt.x + 10);

  // Numeric Point X input in Selection inspector edits coordinate cleanly
  const pointXInput = page.getByLabel("Point X");
  waitRev = await waitNextRev();
  await pointXInput.fill(String(afterNudge.x + 15));
  await pointXInput.press("Enter");
  await waitRev();
  const afterInputX = (
    await tool("read_font", { project_id, glyph_id: "O" })
  ).glyph.contours[0].points.find((p) => p.id === insertedPt.id);
  assert.equal(afterInputX.x, afterNudge.x + 15);

  // Backspace performs smart curve-preserving delete on the inserted smooth point
  waitRev = await waitNextRev();
  await page.keyboard.press("Backspace");
  await waitRev();
  const afterDelete = (await tool("read_font", { project_id, glyph_id: "O" }))
    .glyph.contours[0];
  assert.equal(afterDelete.points.length, afterBend.points.length);
  assert.ok(
    Math.abs(
      afterDelete.points[0].outgoing[0] - afterBend.points[0].outgoing[0],
    ) <= 3 &&
      Math.abs(
        afterDelete.points[0].outgoing[1] - afterBend.points[0].outgoing[1],
      ) <= 3,
    "Expected smart curve delete to preserve cubic handles",
  );

  // Contour start-direction indicators & Select contour move all contour points
  assert.ok((await page.locator('[data-contour-start="true"]').count()) >= 2);
  await page.locator(`[data-node-id="${afterDelete.points[0].id}"]`).click();
  await page.getByRole("button", { name: "Select contour" }).click();
  waitRev = await waitNextRev();
  await page.keyboard.press("Shift+ArrowRight");
  await waitRev();
  const afterContourNudge = (
    await tool("read_font", { project_id, glyph_id: "O" })
  ).glyph.contours[0];
  assert.ok(
    afterContourNudge.points.every(
      (p, idx) => p.x === afterDelete.points[idx].x + 10,
    ),
    "Expected Select contour + nudge to translate every point in contour",
  );
  waitRev = await waitNextRev();
  await page.getByLabel("Undo").click();
  await waitRev();

  // Directly editable LSB and RSB controls (in Manual edit mode) update bearings accurately
  const editToggle = page.getByLabel("Manual edit tools");
  if ((await editToggle.getAttribute("aria-pressed")) !== "true") {
    await editToggle.click();
  }
  const beforeBearings = (
    await tool("read_font", { project_id, characters: "O" })
  ).glyphs[0].bearings;
  const lsbInput = page.getByLabel("Left sidebearing");
  waitRev = await waitNextRev();
  await lsbInput.fill(String(beforeBearings[0] + 15));
  await lsbInput.press("Enter");
  await waitRev();
  const afterLsb = (await tool("read_font", { project_id, characters: "O" }))
    .glyphs[0].bearings;
  assert.deepEqual(afterLsb, [beforeBearings[0] + 15, beforeBearings[1]]);
  waitRev = await waitNextRev();
  await page.getByLabel("Undo").click();
  await waitRev();

  // Open Manual tools disclosure in Inspector and verify master-scoped Polish buttons
  await page.getByText("Manual tools").click();
  await page.getByRole("button", { name: "900" }).click();
  await page.getByRole("button", { name: "Fit" }).click();
  for (const label of ["Simplify", "Harmonize", "Clean", "Auto-space"]) {
    assert.equal(
      await page.getByRole("button", { name: label }).isDisabled(),
      false,
      `Expected ${label} enabled while editing non-default master`,
    );
  }
  const blackBefore = (
    await tool("read_font", {
      project_id,
      characters: "O",
      weights: [400, 900],
    })
  ).glyphs[0].weights;
  const blackNode = page.locator("[data-node-id]").first();
  const blackBox = await blackNode.boundingBox();
  waitRev = await waitNextRev();
  await page.mouse.move(
    blackBox.x + blackBox.width / 2,
    blackBox.y + blackBox.height / 2,
  );
  await page.mouse.down();
  await page.mouse.move(
    blackBox.x + blackBox.width / 2 + 20,
    blackBox.y + blackBox.height / 2 - 12,
    { steps: 4 },
  );
  await page.mouse.up();
  await waitRev();
  const blackAfter = (
    await tool("read_font", {
      project_id,
      characters: "O",
      weights: [400, 900],
    })
  ).glyphs[0].weights;
  assert.deepEqual(
    blackAfter["400"].contours[0].bounds,
    blackBefore["400"].contours[0].bounds,
    "Editing Black 900 must leave Regular 400 untouched",
  );
  assert.notDeepEqual(
    blackAfter["900"].contours[0].bounds,
    blackBefore["900"].contours[0].bounds,
    "Editing Black 900 must update Black master geometry",
  );
  waitRev = await waitNextRev();
  await page.getByLabel("Undo").click();
  await waitRev();
  await page.getByRole("button", { name: "400" }).click();
  assert.equal(
    await page.getByRole("button", { name: "Simplify" }).isDisabled(),
    false,
    "Expected Simplify re-enabled on Regular 400",
  );

  // Outer-weight crash regression: select an outer master (Heavy 950) and then
  // Undo its creation so the stops shrink to [400, 900] while weight state is 950.
  // Studio must clamp cleanly to 900 instead of throwing in atWeight().
  const revBeforeHeavy = Number(
    (await page.locator(".rev-tag").textContent())?.slice(1),
  );
  await tool("apply_edit", {
    project_id,
    expected_revision: revBeforeHeavy,
    label: "Add Heavy 950 master",
    operations: [
      { op: "create_master", id: "heavy", name: "Heavy", weight: 950 },
    ],
  });
  await page.waitForFunction(
    (n) => document.querySelector(".rev-tag")?.textContent === `r${n}`,
    revBeforeHeavy + 1,
  );
  const axisSection = page.getByLabel("Weight axis");
  await axisSection.getByRole("button", { name: "950" }).click();
  assert.equal(
    (await axisSection.locator("output").textContent())?.trim(),
    "950",
  );
  waitRev = await waitNextRev();
  await page.getByLabel("Undo").click();
  await waitRev();
  assert.equal(
    (await axisSection.locator("output").textContent())?.trim(),
    "900",
    "Expected out-of-range weight 950 to clamp cleanly to max stop 900 after Undo",
  );
  assert.equal(
    await page.getByRole("button", { name: "Simplify" }).isDisabled(),
    false,
    "Expected Simplify enabled on clamped Black 900 stop",
  );

  // Incompatible master (!matching) must still reflect the clicked stop in WeightAxis.
  const revBeforeMismatch = Number(
    (await page.locator(".rev-tag").textContent())?.slice(1),
  );
  await tool("apply_edit", {
    project_id,
    expected_revision: revBeforeMismatch,
    label: "Break O Black 900 compatibility",
    operations: [
      {
        op: "edit_source",
        source: "black",
        glyph: beforeO.id,
        drawing: {
          advance: 760,
          contours: [
            ...beforeO.contours,
            {
              id: "extra_black_c",
              role: "outline",
              points: [
                { id: "eb1", x: 10, y: 10, smooth: false },
                { id: "eb2", x: 50, y: 10, smooth: false },
                { id: "eb3", x: 50, y: 50, smooth: false },
              ],
            },
          ],
        },
      },
    ],
  });
  await page.waitForFunction(
    (n) => document.querySelector(".rev-tag")?.textContent === `r${n}`,
    revBeforeMismatch + 1,
  );
  await axisSection.getByRole("button", { name: "900" }).click();
  assert.equal(
    (await axisSection.locator("output").textContent())?.trim(),
    "900",
    "Expected incompatible WeightAxis readout to show active stop 900",
  );
  assert.ok(
    (
      await axisSection
        .getByRole("button", { name: "900" })
        .getAttribute("class")
    )?.includes("active"),
    "Expected incompatible 900 stop button to be active",
  );
  waitRev = await waitNextRev();
  await page.getByLabel("Undo").click();
  await waitRev();
  await axisSection.getByRole("button", { name: "400" }).click();

  // Rapid arrow-key repeat must not fire colliding commits / STALE_REVISION toasts.
  await page.locator("[data-node-id]").first().click();
  waitRev = await waitNextRev();
  for (let k = 0; k < 4; k += 1) await page.keyboard.press("ArrowRight");
  await waitRev();
  await delay(120);
  assert.equal(
    await page.locator(".toast-failed").count(),
    0,
    "Rapid arrow repeat must not trigger failed STALE_REVISION toast",
  );
  waitRev = await waitNextRev();
  await page.getByLabel("Undo").click();
  await waitRev();

  // Figma-style canvas navigation:
  // - Trackpad pinch (ctrlKey) / Cmd+wheel zooms smoothly, proportionally, anchored to cursor
  // - Plain two-finger scroll pans smoothly in 2D without changing scale
  // - Soft pan bounds prevent getting lost in empty space; Fit / Center glyph always recovers
  // - Blank-canvas drag pans in Normal view and draws marquee selection in Manual Edit mode
  const canvasEl = page.locator(".glyph-canvas");
  const parseVb = async (loc = canvasEl) => {
    const [x, y, w, h] = ((await loc.getAttribute("viewBox")) ?? "")
      .split(" ")
      .map(Number);
    return { x, y, w, h };
  };
  const screenToSvg = async (loc, clientX, clientY) =>
    loc.evaluate(
      (svg, pt) => {
        const vb = svg.getAttribute("viewBox").split(" ").map(Number);
        const r = svg.getBoundingClientRect();
        const s = Math.min(r.width / vb[2], r.height / vb[3]);
        const ox = (r.width - vb[2] * s) / 2;
        const oy = (r.height - vb[3] * s) / 2;
        return [
          vb[0] + (pt.x - r.left - ox) / s,
          vb[1] + (pt.y - r.top - oy) / s,
        ];
      },
      { x: clientX, y: clientY },
    );

  // Ensure Normal view first so we test normal-mode blank-canvas pan cleanly
  if (
    (await page
      .getByLabel("Manual edit tools")
      .getAttribute("aria-pressed")) === "true"
  ) {
    await page.getByLabel("Manual edit tools").click();
  }
  await page.getByRole("button", { name: "Fit" }).click();
  const vbFit = await parseVb();
  const cBox = await canvasEl.boundingBox();
  assert.equal(await page.getByLabel("Reset zoom").textContent(), "100%");

  // 1) Trackpad pinch burst: 20 fine deltaY=-2 events (ctrlKey=true) at off-center anchor
  //    produces a calm, controllable ~1.2x-1.6x zoom (not a runaway 8x jump) and keeps the
  //    SVG point under the cursor anchored.
  const anchorClientX = cBox.x + cBox.width * 0.32;
  const anchorClientY = cBox.y + cBox.height * 0.38;
  const svgBeforePinch = await screenToSvg(
    canvasEl,
    anchorClientX,
    anchorClientY,
  );
  await canvasEl.evaluate(
    (svg, pt) => {
      for (let i = 0; i < 20; i += 1) {
        svg.dispatchEvent(
          new WheelEvent("wheel", {
            deltaY: -2,
            ctrlKey: true,
            clientX: pt.x,
            clientY: pt.y,
            bubbles: true,
            cancelable: true,
          }),
        );
      }
    },
    { x: anchorClientX, y: anchorClientY },
  );
  await delay(60);
  const vbAfterPinch = await parseVb();
  const pinchRatio = vbFit.w / vbAfterPinch.w;
  assert.ok(
    pinchRatio > 1.15 && pinchRatio < 1.65,
    `Expected calm proportional trackpad pinch zoom (1.15x-1.65x), got ${pinchRatio.toFixed(2)}x`,
  );
  const svgAfterPinch = await screenToSvg(
    canvasEl,
    anchorClientX,
    anchorClientY,
  );
  assert.ok(
    Math.hypot(
      svgAfterPinch[0] - svgBeforePinch[0],
      svgAfterPinch[1] - svgBeforePinch[1],
    ) < 3,
    `Expected zoom anchored under cursor (${svgBeforePinch} -> ${svgAfterPinch})`,
  );
  assert.ok(
    !consoleWarnings.some((w) => w.includes("preventDefault")),
    `Unexpected passive wheel warning: ${consoleWarnings.join("; ")}`,
  );

  // 2) Discrete Cmd/Ctrl + wheel detent zooms smoothly by one controlled step
  await canvasEl.evaluate(
    (svg, pt) => {
      svg.dispatchEvent(
        new WheelEvent("wheel", {
          deltaY: -120,
          ctrlKey: true,
          clientX: pt.x,
          clientY: pt.y,
          bubbles: true,
          cancelable: true,
        }),
      );
    },
    { x: cBox.x + cBox.width / 2, y: cBox.y + cBox.height / 2 },
  );
  await delay(40);
  const vbAfterDetent = await parseVb();
  const detentRatio = vbAfterPinch.w / vbAfterDetent.w;
  assert.ok(
    detentRatio > 1.12 && detentRatio < 1.45,
    `Expected controlled discrete Ctrl+wheel step (1.12x-1.45x), got ${detentRatio.toFixed(2)}x`,
  );

  // 3) Plain two-finger wheel scroll pans smoothly in 2D without changing scale
  await page.mouse.move(cBox.x + cBox.width / 2, cBox.y + cBox.height / 2);
  await page.mouse.wheel(90, 70);
  await delay(60);
  const vbAfterWheelPan = await parseVb();
  assert.ok(
    Math.abs(vbAfterWheelPan.w - vbAfterDetent.w) < 0.1,
    `Expected plain two-finger wheel to pan without changing scale (${vbAfterDetent.w} -> ${vbAfterWheelPan.w})`,
  );
  assert.ok(
    vbAfterWheelPan.x > vbAfterDetent.x + 10 &&
      vbAfterWheelPan.y > vbAfterDetent.y + 10,
    `Expected plain two-finger wheel to pan X/Y (${JSON.stringify(vbAfterDetent)} -> ${JSON.stringify(vbAfterWheelPan)})`,
  );

  // 4) Soft pan clamping prevents losing the glyph into infinity; extreme zoom + pan shows
  //    Center glyph recovery button and clicking it restores 100% centered view.
  for (let i = 0; i < 6; i += 1) {
    await page.getByLabel("Zoom in").click();
  }
  await page.mouse.move(cBox.x + cBox.width / 2, cBox.y + cBox.height / 2);
  await page.mouse.wheel(50000, 50000);
  await delay(60);
  const vbClamped = await parseVb();
  assert.ok(
    vbClamped.x < 3000 && vbClamped.y < 3000,
    `Expected soft pan clamping to bound camera, got ${JSON.stringify(vbClamped)}`,
  );
  await page.getByLabel("Center glyph").waitFor();
  await page.getByLabel("Center glyph").click();
  const vbReset = await parseVb();
  assert.ok(
    Math.abs(vbReset.w - vbFit.w) < 1 && Math.abs(vbReset.x - vbFit.x) < 1,
    `Expected Center glyph recovery to restore fit (${JSON.stringify(vbFit)} vs ${JSON.stringify(vbReset)})`,
  );
  assert.equal(await page.getByLabel("Reset zoom").textContent(), "100%");

  // 4b) Discoverable Pan tool in Normal view locks Hand pan so dragging over a node pans
  //     the canvas instead of modifying glyph outlines.
  const revBeforePanLock = await page.locator(".rev-tag").textContent();
  await page.getByLabel("Pan tool").click();
  assert.equal(
    await page.getByLabel("Pan tool").getAttribute("aria-pressed"),
    "true",
  );
  const lockNodeBox = await page
    .locator("[data-node-id]")
    .first()
    .boundingBox();
  assert.ok(lockNodeBox, "Expected visible node box");
  await page.mouse.move(
    lockNodeBox.x + lockNodeBox.width / 2,
    lockNodeBox.y + lockNodeBox.height / 2,
  );
  await page.mouse.down();
  await page.mouse.move(
    lockNodeBox.x + lockNodeBox.width / 2 + 50,
    lockNodeBox.y + lockNodeBox.height / 2 + 30,
    { steps: 4 },
  );
  await page.mouse.up();
  const vbAfterPanLock = await parseVb();
  assert.ok(
    vbAfterPanLock.x < vbFit.x - 15,
    `Expected locked Pan tool dragging over node to pan (${vbFit.x} -> ${vbAfterPanLock.x})`,
  );
  assert.equal(
    await page.locator(".rev-tag").textContent(),
    revBeforePanLock,
    "Pan tool must never mutate glyph geometry",
  );
  await page.getByLabel("Pan tool").click();
  await page.getByRole("button", { name: "Fit" }).click();

  // 5) Blank-canvas drag in Normal view pans the canvas (no marquee selection),
  //    while blank-canvas drag in Manual Edit mode (Select tool) draws a marquee selection.
  const blankStart = { x: cBox.x + 28, y: cBox.y + 28 };
  await page.mouse.move(blankStart.x, blankStart.y);
  await page.mouse.down();
  await page.mouse.move(blankStart.x + 70, blankStart.y + 45, { steps: 4 });
  assert.equal(
    await page.locator(".marquee-box").count(),
    0,
    "Dragging blank canvas in Normal view must pan, not draw marquee box",
  );
  await page.mouse.up();
  const vbAfterDragPan = await parseVb();
  assert.ok(
    vbAfterDragPan.x < vbFit.x - 20 && vbAfterDragPan.y < vbFit.y - 15,
    `Expected blank-canvas drag in Normal view to pan (${JSON.stringify(vbFit)} -> ${JSON.stringify(vbAfterDragPan)})`,
  );
  await page.getByLabel("Reset zoom").click();

  // Switch to Edit mode: blank-canvas drag over O draws marquee and selects enclosed nodes
  await page.getByLabel("Manual edit tools").click();
  const vbEdit = await parseVb();
  await page.mouse.move(cBox.x + 18, cBox.y + 18);
  await page.mouse.down();
  await page.mouse.move(cBox.x + cBox.width - 18, cBox.y + cBox.height - 18, {
    steps: 4,
  });
  assert.equal(
    await page.locator(".marquee-box").count(),
    1,
    "Expected marquee box when dragging blank canvas in Edit mode",
  );
  await page.mouse.up();
  assert.ok(
    (await page.locator(".point-selected").count()) >= 4,
    "Expected marquee drag in Edit mode to select enclosed points",
  );
  const vbAfterMarquee = await parseVb();
  assert.ok(
    Math.abs(vbAfterMarquee.x - vbEdit.x) < 1,
    "Marquee selection in Edit mode must not pan view",
  );
  await page.keyboard.press("Escape");

  // 5b) Independent canvas view toggles: Nodes/Handles and subtle font-unit Grid.
  //     Verify all 4 combinations, zero glyph mutation, visual-only grid (no snapping),
  //     exact font-unit anchoring + pan/zoom interval adaptation, Ruler compatibility,
  //     and restored editing when Nodes are shown again.
  if (
    (await page
      .getByLabel("Manual edit tools")
      .getAttribute("aria-pressed")) === "true"
  ) {
    await page.getByLabel("Manual edit tools").click();
  }
  await page.getByRole("button", { name: "Fit" }).click();
  const nodesBtn = page.getByLabel("Nodes");
  const gridBtn = page.getByLabel("Grid");
  const revBeforeToggles = await page.locator(".rev-tag").textContent();

  // State 1: Nodes ON, Grid OFF (default)
  assert.equal(await nodesBtn.getAttribute("aria-pressed"), "true");
  assert.equal(await gridBtn.getAttribute("aria-pressed"), "false");
  assert.ok((await page.locator(".node-dot").count()) >= 4);
  assert.equal(await page.locator(".font-grid-layer").count(), 0);
  assert.equal(await page.locator(".canvas-grid-badge").count(), 0);

  // State 2: Nodes OFF, Grid OFF -> raw filled character, zero nodes/handles, guides preserved
  await nodesBtn.click();
  assert.equal(await nodesBtn.getAttribute("aria-pressed"), "false");
  assert.equal(await page.locator(".node-dot").count(), 0);
  assert.equal(await page.locator(".handle-dot").count(), 0);
  assert.equal(await page.locator(".kink-ring").count(), 0);
  assert.equal(await page.locator(".glyph-fill").count(), 1);
  assert.ok((await page.locator(".guide-line").count()) >= 5);

  // State 3: Nodes OFF, Grid ON -> raw glyph over font-unit square grid with readable interval
  await gridBtn.click();
  assert.equal(await gridBtn.getAttribute("aria-pressed"), "true");
  assert.equal(await page.locator(".node-dot").count(), 0);
  const gridMetaFit = await page.locator(".font-grid-layer").evaluate((el) => {
    const pat = el.querySelector("#font-unit-grid");
    const rect = el.querySelector(".font-grid-rect");
    return {
      minor: Number(el.getAttribute("data-grid-minor")),
      major: Number(el.getAttribute("data-grid-major")),
      patUnits: pat?.getAttribute("patternUnits"),
      patX: pat?.getAttribute("x"),
      patY: pat?.getAttribute("y"),
      patW: Number(pat?.getAttribute("width")),
      patH: Number(pat?.getAttribute("height")),
      rectW: Number(rect?.getAttribute("width")),
    };
  });
  assert.equal(gridMetaFit.patUnits, "userSpaceOnUse");
  assert.equal(gridMetaFit.patX, "0");
  assert.equal(gridMetaFit.patY, "0");
  assert.equal(gridMetaFit.patW, gridMetaFit.patH);
  assert.equal(gridMetaFit.patW, gridMetaFit.major);
  assert.ok(gridMetaFit.minor > 0 && gridMetaFit.rectW > 1000);
  const badgeFitText = await page.locator(".canvas-grid-badge").textContent();
  assert.equal(
    badgeFitText?.trim(),
    `Grid ${gridMetaFit.minor}u · ${gridMetaFit.major}u`,
  );

  // Zooming in adapts the font-unit grid interval finer and updates the badge; panning keeps coverage
  for (let i = 0; i < 6; i += 1) {
    await page.getByLabel("Zoom in").click();
  }
  const minorZoomed = Number(
    await page.locator(".font-grid-layer").getAttribute("data-grid-minor"),
  );
  assert.ok(
    minorZoomed < gridMetaFit.minor,
    `Expected zooming in to refine grid interval (${gridMetaFit.minor}u -> ${minorZoomed}u)`,
  );
  const badgeZoomedText = await page
    .locator(".canvas-grid-badge")
    .textContent();
  assert.ok(badgeZoomedText?.includes(`Grid ${minorZoomed}u`));
  await page.mouse.move(cBox.x + cBox.width / 2, cBox.y + cBox.height / 2);
  await page.mouse.wheel(120, 80);
  await delay(50);
  const gridStillCovers = await page
    .locator(".glyph-canvas")
    .evaluate((svg) => {
      const vb = svg.getAttribute("viewBox").split(" ").map(Number);
      const rect = svg.querySelector(".font-grid-rect");
      const rx = Number(rect.getAttribute("x"));
      const ry = Number(rect.getAttribute("y"));
      const rw = Number(rect.getAttribute("width"));
      const rh = Number(rect.getAttribute("height"));
      return (
        rx <= vb[0] &&
        ry <= vb[1] &&
        rx + rw >= vb[0] + vb[2] &&
        ry + rh >= vb[1] + vb[3]
      );
    });
  assert.equal(
    gridStillCovers,
    true,
    "Grid rect must cover full panned viewBox",
  );
  await page.getByRole("button", { name: "Fit" }).click();

  // Ruler tool still works cleanly with Grid ON and Nodes OFF
  await page.keyboard.press("m");
  await page.mouse.move(cBox.x + 80, cBox.y + 80);
  await page.mouse.down();
  await page.mouse.move(cBox.x + 150, cBox.y + 120, { steps: 3 });
  assert.equal(await page.locator(".ruler-overlay").count(), 1);
  await page.mouse.up();
  await page.keyboard.press("v");

  // State 4: Nodes ON, Grid ON -> restores node editing without snapping to grid, and no prior data mutation
  assert.equal(
    await page.locator(".rev-tag").textContent(),
    revBeforeToggles,
    "Toggling Nodes/Grid must never mutate glyph data",
  );
  await nodesBtn.click();
  assert.equal(await nodesBtn.getAttribute("aria-pressed"), "true");
  assert.equal(await gridBtn.getAttribute("aria-pressed"), "true");
  assert.ok((await page.locator(".node-dot").count()) >= 4);
  assert.equal(await page.locator(".font-grid-layer").count(), 1);

  const restoreNode = page.locator("[data-node-id]").first();
  const restoreNodeId = await restoreNode.getAttribute("data-node-id");
  const restoreBox = await restoreNode.boundingBox();
  assert.ok(restoreBox, "Expected restored node box");
  waitRev = await waitNextRev();
  await page.mouse.move(
    restoreBox.x + restoreBox.width / 2,
    restoreBox.y + restoreBox.height / 2,
  );
  await page.mouse.down();
  await page.mouse.move(
    restoreBox.x + restoreBox.width / 2 + 13,
    restoreBox.y + restoreBox.height / 2 - 9,
    { steps: 4 },
  );
  await page.mouse.up();
  await waitRev();
  const movedWithGrid = (
    await tool("read_font", { project_id, glyph_id: "O" })
  ).glyph.contours
    .flatMap((c) => c.points)
    .find((p) => p.id === restoreNodeId);
  assert.ok(movedWithGrid, "Expected edited node after restoring Nodes");
  // Regression: point coordinate HUD stays below .stage-title and clear of tools + Grid badge
  const readoutBox = await page.locator(".point-readout").boundingBox();
  const stageHeadBox = await page.locator(".stage-head-controls").boundingBox();
  const gridBadgeBox = await page.locator(".canvas-grid-badge").boundingBox();
  assert.ok(readoutBox && stageHeadBox && gridBadgeBox);
  assert.ok(
    readoutBox.y >= stageHeadBox.y + stageHeadBox.height - 1,
    `Point readout (${readoutBox.y}) must sit below stage tools (${stageHeadBox.y + stageHeadBox.height})`,
  );
  assert.ok(
    readoutBox.x + readoutBox.width <= gridBadgeBox.x - 4,
    "Point readout must not collide with the Grid scale badge",
  );
  // Restore clean state via Undo and turn Grid back OFF
  waitRev = await waitNextRev();
  await page.getByLabel("Undo").click();
  await waitRev();
  await gridBtn.click();
  assert.equal(await page.locator(".font-grid-layer").count(), 0);

  // Shortcuts help dialog opens and closes cleanly
  if (
    (await page
      .getByLabel("Manual edit tools")
      .getAttribute("aria-pressed")) !== "true"
  ) {
    await page.getByLabel("Manual edit tools").click();
  }
  await page.getByLabel("Keyboard shortcuts").click();
  await page.getByRole("dialog", { name: "Keyboard shortcuts" }).waitFor();
  await page.keyboard.press("Escape");

  // Straight line segment on H bends directly into a cubic curve & converts back to line
  await page.locator(".glyph-tile", { hasText: "H" }).first().click();
  await page.getByLabel("Glyph editor for H").waitFor();
  const hBefore = (await tool("read_font", { project_id, glyph_id: "H" }))
    .glyph;
  const hSegIdx = hBefore.contours[0].points.findIndex((a, i, arr) => {
    const b = arr[(i + 1) % arr.length];
    return Math.hypot(b.x - a.x, b.y - a.y) > 200;
  });
  assert.ok(hSegIdx >= 0, "Expected long straight segment on H");
  const hSeg = page.locator(
    `[data-segment-id="${hBefore.contours[0].id}:${hSegIdx}"]`,
  );
  const hSegBox = await hSeg.boundingBox();
  assert.ok(hSegBox, "Expected visible segment box on H");
  waitRev = await waitNextRev();
  await page.mouse.move(
    hSegBox.x + hSegBox.width / 2,
    hSegBox.y + hSegBox.height / 2,
  );
  await page.mouse.down();
  await page.mouse.move(
    hSegBox.x + hSegBox.width / 2 + 24,
    hSegBox.y + hSegBox.height / 2 + 16,
    { steps: 4 },
  );
  await page.mouse.up();
  await waitRev();
  const hBent = (await tool("read_font", { project_id, glyph_id: "H" })).glyph
    .contours[0];
  const hNextIdx = (hSegIdx + 1) % hBent.points.length;
  assert.ok(
    hBent.points[hSegIdx].outgoing && hBent.points[hNextIdx].incoming,
    "Expected straight segment to bend into cubic curve",
  );
  waitRev = await waitNextRev();
  await page.keyboard.press("l");
  await waitRev();
  const hLineAgain = (await tool("read_font", { project_id, glyph_id: "H" }))
    .glyph.contours[0];
  assert.equal(hLineAgain.points[hSegIdx].outgoing ?? null, null);
  assert.equal(hLineAgain.points[hNextIdx].incoming ?? null, null);

  // Draggable advance-width guide updates advance live
  const advHandle = page.locator('[data-advance-handle="true"]');
  const advBox = await advHandle.boundingBox();
  assert.ok(advBox, "Expected draggable advance guide");
  const advBefore = hBefore.advance;
  waitRev = await waitNextRev();
  await page.mouse.move(
    advBox.x + advBox.width / 2,
    advBox.y + advBox.height / 2,
  );
  await page.mouse.down();
  await page.mouse.move(
    advBox.x + advBox.width / 2 + 30,
    advBox.y + advBox.height / 2,
    { steps: 4 },
  );
  await page.mouse.up();
  await waitRev();
  const advAfter = (await tool("read_font", { project_id, glyph_id: "H" }))
    .glyph.advance;
  assert.ok(
    advAfter > advBefore,
    `Expected advance to grow (${advBefore} -> ${advAfter})`,
  );

  // Add punctuation glyph "!" (readable sanitized ID u0021) + draw closed contour with Pen tool
  const addInput = page.getByLabel("Add glyph character");
  waitRev = await waitNextRev();
  await addInput.fill("!");
  await addInput.press("Enter");
  await waitRev();
  await page.getByLabel("Glyph editor for !").waitFor();

  if (
    (await page
      .getByLabel("Manual edit tools")
      .getAttribute("aria-pressed")) !== "true"
  ) {
    await page.getByLabel("Manual edit tools").click();
  }
  await page.getByRole("button", { name: "Pen" }).click();
  const canvasBox = await page.locator(".glyph-canvas").boundingBox();
  assert.ok(canvasBox, "Expected canvas bounding box");
  const p1 = {
    x: canvasBox.x + canvasBox.width * 0.42,
    y: canvasBox.y + canvasBox.height * 0.3,
  };
  const p2 = {
    x: canvasBox.x + canvasBox.width * 0.56,
    y: canvasBox.y + canvasBox.height * 0.35,
  };
  const p3 = {
    x: canvasBox.x + canvasBox.width * 0.49,
    y: canvasBox.y + canvasBox.height * 0.68,
  };
  await page.mouse.click(p1.x, p1.y);
  // Click-drag on p2 to create smooth cubic handles
  await page.mouse.move(p2.x, p2.y);
  await page.mouse.down();
  await page.mouse.move(p2.x + 18, p2.y + 32, { steps: 4 });
  await page.mouse.up();
  await page.mouse.click(p3.x, p3.y);
  // Close by clicking start point p1
  waitRev = await waitNextRev();
  await page.mouse.click(p1.x, p1.y);
  await waitRev();

  const bang = (await tool("read_font", { project_id, glyph_id: "!" })).glyph;
  assert.equal(bang.id, "u0021");
  assert.equal(bang.contours.length, 1);
  assert.equal(bang.contours[0].role, "outline");
  assert.equal(bang.contours[0].points.length, 3);
  assert.ok(
    bang.contours[0].points[1].outgoing && bang.contours[0].points[1].incoming,
    "Expected Pen drag point to have cubic handles",
  );
  if (process.env.FONTCEL_EDITOR_SCREENSHOT) {
    await page.getByRole("button", { name: "Select" }).click();
    await page.locator(".glyph-tile", { hasText: "O" }).first().click();
    await page.getByLabel("Glyph editor for O").waitFor();
    await page.locator(`[data-node-id="${smoothPt.id}"]`).click();
    await page.screenshot({ path: process.env.FONTCEL_EDITOR_SCREENSHOT });
  }

  // 2c. Verify production Studio tools: Craft (anchors/layers), Kern, FEA, QA pre-flight,
  // RTL proof toggle, and HTTP /exports/ download endpoint.
  await page.getByRole("button", { name: "Select" }).click();
  await page.locator(".glyph-tile", { hasText: "H" }).first().click();
  await page.getByLabel("Glyph editor for H").waitFor();

  // Add an anchor via Craft tab and confirm it renders on the canvas
  waitRev = await waitNextRev();
  await page.getByLabel("Anchor name").fill("top");
  await page.getByLabel("Anchor X").fill("310");
  await page.getByLabel("Anchor Y").fill("700");
  await page
    .locator(".studio-tabs-panel")
    .getByRole("button", { name: "Add" })
    .first()
    .click();
  await waitRev();
  await page.locator('[data-anchor-name="top"]').waitFor();

  // Copy to background layer and toggle visibility
  waitRev = await waitNextRev();
  await page.getByRole("button", { name: "Copy to BG" }).click();
  await waitRev();

  // Kern tab: add H/O kerning pair
  await page.getByRole("tab", { name: "Kern" }).click();
  waitRev = await waitNextRev();
  await page.getByLabel("Kern left").fill("H");
  await page.getByLabel("Kern right").fill("O");
  await page.getByLabel("Kern value").fill("-35");
  await page.getByRole("button", { name: "Set", exact: true }).click();
  await waitRev();
  const kernCheck = await tool("read_font", { project_id, pairs: ["HO"] });
  assert.equal(kernCheck.pairs.HO.effective, -35);

  // FEA tab: save custom OpenType feature code
  await page.getByRole("tab", { name: "FEA" }).click();
  waitRev = await waitNextRev();
  await page
    .getByLabel("OpenType FEA source")
    .fill("feature ss01 {\n  sub H by H;\n} ss01;");
  await page.getByRole("button", { name: "Save FEA" }).click();
  await waitRev();

  // QA tab: run real binary pre-flight check via validate_font
  await page.getByRole("tab", { name: "QA" }).click();
  await page.getByRole("button", { name: "Run QA" }).click();
  await page.locator(".qa-results").waitFor();
  const qaText = await page.locator(".qa-results").textContent();
  assert.ok(qaText?.includes("Pass"), `Expected QA results, got: ${qaText}`);

  // RTL proof toggle (inside Proof options) sets dir="rtl" on the live proof input
  await page.getByRole("button", { name: "Proof options" }).click();
  await page.getByRole("button", { name: "RTL" }).click();
  assert.equal(await page.getByLabel("Proof text").getAttribute("dir"), "rtl");
  await page.getByRole("button", { name: "RTL" }).click();
  await page.getByRole("button", { name: "Proof options" }).click();

  // 2d. Keyboard glyph navigation (desktop 1280x820):
  // ArrowLeft/ArrowRight moves across glyphs when no points are selected,
  // while preserving arrow keys in text inputs, selects, and manual point nudging.
  await page.getByLabel("Glyph editor for H").waitFor();
  await page.keyboard.press("Escape");
  await page.keyboard.press("ArrowRight");
  await page.getByLabel("Glyph editor for O").waitFor();
  await page.keyboard.press("ArrowLeft");
  await page.getByLabel("Glyph editor for H").waitFor();
  // Clamps cleanly at the first glyph
  await page.keyboard.press("ArrowLeft");
  await page.getByLabel("Glyph editor for H").waitFor();

  // Preserves normal arrow keys inside text inputs (Proof text)
  const deskProof = page.getByLabel("Proof text");
  await deskProof.focus();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowLeft");
  await page.getByLabel("Glyph editor for H").waitFor();

  // Preserves normal arrow keys on <select> (Active project) and <input type="range"> (Weight)
  await page.getByLabel("Active project").focus();
  await page.keyboard.press("ArrowRight");
  await page.getByLabel("Glyph editor for H").waitFor();

  const deskWeight = page.getByLabel("Weight", { exact: true });
  await deskWeight.focus();
  await page.keyboard.press("ArrowRight");
  await page.getByLabel("Glyph editor for H").waitFor();
  await deskWeight.fill("400");

  // Preserves manual outline editing: selecting a node nudges it instead of changing glyph,
  // and Escape restores arrow-key glyph navigation.
  await page.locator(".glyph-tile", { hasText: "O" }).first().click();
  await page.getByLabel("Glyph editor for O").waitFor();
  const navBeforeO = (await tool("read_font", { project_id, glyph_id: "O" }))
    .glyph;
  const navPt = navBeforeO.contours[0].points[0];
  await page.locator(`[data-node-id="${navPt.id}"]`).click();
  waitRev = await waitNextRev();
  await page.keyboard.press("ArrowRight");
  await waitRev();
  await page.getByLabel("Glyph editor for O").waitFor();
  const navAfterNudge = (
    await tool("read_font", { project_id, glyph_id: "O" })
  ).glyph.contours[0].points.find((p) => p.id === navPt.id);
  assert.equal(
    navAfterNudge.x,
    navPt.x + 1,
    "Expected ArrowRight with selected point to nudge point +1u, not change glyph",
  );
  waitRev = await waitNextRev();
  await page.getByLabel("Undo").click();
  await waitRev();
  await page.keyboard.press("Escape");
  await page.keyboard.press("ArrowLeft");
  await page.getByLabel("Glyph editor for H").waitFor();

  // 2e. Narrow Claude side-pane (512x820) responsive layout & interaction test:
  // checks zero bounding-box overlap, zero horizontal overflow, prominent Live Proof,
  // progressive disclosure, and delete + undo/restore flows.
  const narrowPage = await browser.newPage({
    viewport: { width: 512, height: 820 },
  });
  narrowPage.on("pageerror", (err) => errors.push(err.message));
  await narrowPage.goto(`${base}/?project=${project_id}`);
  await narrowPage.getByLabel("Active project").waitFor();
  await narrowPage.getByLabel("Proof text").waitFor();

  async function assertNoOverlap(targetPage, containerSelector, label) {
    const check = await targetPage.evaluate((sel) => {
      const rootEl = document.querySelector(sel);
      if (!rootEl) return { missing: true };
      const vw = document.documentElement.clientWidth;
      const items = Array.from(
        rootEl.querySelectorAll("button, select, input, .rev-tag, .brand-icon"),
      )
        .filter((el) => {
          const st = getComputedStyle(el);
          if (st.display === "none" || st.visibility === "hidden") return false;
          if (el.closest(".topbar-popover")) return false;
          const r = el.getBoundingClientRect();
          return r.width > 1 && r.height > 1;
        })
        .map((el) => {
          const r = el.getBoundingClientRect();
          return {
            name:
              el.getAttribute("aria-label") ||
              el.textContent?.trim() ||
              el.tagName,
            left: Math.round(r.left * 10) / 10,
            top: Math.round(r.top * 10) / 10,
            right: Math.round(r.right * 10) / 10,
            bottom: Math.round(r.bottom * 10) / 10,
          };
        });
      const overlaps = [];
      for (let i = 0; i < items.length; i += 1) {
        for (let j = i + 1; j < items.length; j += 1) {
          const a = items[i];
          const b = items[j];
          const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
          const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          if (ox > 1 && oy > 1) {
            overlaps.push({ a, b, ox, oy });
          }
        }
      }
      const outOfBounds = items.filter(
        (it) => it.left < -1 || it.right > vw + 1,
      );
      return {
        missing: false,
        overflowX: document.documentElement.scrollWidth > vw + 1,
        scrollWidth: document.documentElement.scrollWidth,
        vw,
        overlaps,
        outOfBounds,
        count: items.length,
      };
    }, containerSelector);
    assert.equal(check.missing, false, `Missing ${label}`);
    assert.equal(
      check.overflowX,
      false,
      `${label} caused horizontal overflow (${check.scrollWidth} > ${check.vw})`,
    );
    assert.deepEqual(
      check.overlaps,
      [],
      `${label} has overlapping controls at 512px: ${JSON.stringify(check.overlaps)}`,
    );
    assert.deepEqual(
      check.outOfBounds,
      [],
      `${label} has clipped/out-of-bounds controls at 512px: ${JSON.stringify(check.outOfBounds)}`,
    );
  }

  // Topbar, Live Proof header, Stage header, and Stage bar have zero overlaps at 512px
  await assertNoOverlap(narrowPage, ".topbar", "narrow topbar");
  await assertNoOverlap(narrowPage, ".proof-controls", "narrow proof header");
  await assertNoOverlap(narrowPage, ".stage-title", "narrow stage header");
  await assertNoOverlap(narrowPage, ".stage-bar", "narrow stage bar");

  // Narrow 512px canvas controls: blank-canvas drag pans cleanly, pinch zooms smoothly, Fit recovers
  const narrowCanvas = narrowPage.locator(".glyph-canvas");
  const narrowVb0 = ((await narrowCanvas.getAttribute("viewBox")) ?? "")
    .split(" ")
    .map(Number);
  const narrowCBox = await narrowCanvas.boundingBox();
  assert.ok(narrowCBox, "Expected narrow canvas box");
  await narrowPage.mouse.move(narrowCBox.x + 20, narrowCBox.y + 20);
  await narrowPage.mouse.down();
  await narrowPage.mouse.move(narrowCBox.x + 70, narrowCBox.y + 50, {
    steps: 4,
  });
  await narrowPage.mouse.up();
  const narrowVbPan = ((await narrowCanvas.getAttribute("viewBox")) ?? "")
    .split(" ")
    .map(Number);
  assert.ok(
    narrowVbPan[0] < narrowVb0[0] - 15,
    `Expected 512px blank-canvas drag to pan (${narrowVb0[0]} -> ${narrowVbPan[0]})`,
  );
  await narrowPage.getByLabel("Zoom in").click();
  const narrowVbZoom = ((await narrowCanvas.getAttribute("viewBox")) ?? "")
    .split(" ")
    .map(Number);
  assert.ok(
    narrowVbZoom[2] < narrowVb0[2],
    `Expected 512px Zoom in button to narrow viewBox (${narrowVb0[2]} -> ${narrowVbZoom[2]})`,
  );
  await narrowPage.getByRole("button", { name: "Fit" }).click();
  const narrowVbFit = ((await narrowCanvas.getAttribute("viewBox")) ?? "")
    .split(" ")
    .map(Number);
  assert.ok(
    Math.abs(narrowVbFit[0] - narrowVb0[0]) < 1 &&
      Math.abs(narrowVbFit[2] - narrowVb0[2]) < 1,
    "Expected Fit at 512px to restore default centered view",
  );
  // Narrow 512px Nodes & Grid toggles work cleanly with zero stage-bar overlap
  await narrowPage.getByLabel("Nodes").click();
  assert.equal(await narrowPage.locator(".node-dot").count(), 0);
  await narrowPage.getByLabel("Grid").click();
  assert.equal(await narrowPage.locator(".font-grid-layer").count(), 1);
  await narrowPage.locator(".canvas-grid-badge").waitFor();
  await narrowPage.getByLabel("Nodes").click();
  await narrowPage.getByLabel("Grid").click();
  assert.ok((await narrowPage.locator(".node-dot").count()) >= 4);
  assert.equal(await narrowPage.locator(".font-grid-layer").count(), 0);

  // Live Proof is prominent near the top of the 512px side pane
  const narrowProofBox = await narrowPage.locator(".proof-bar").boundingBox();
  assert.ok(
    narrowProofBox && narrowProofBox.y < 100 && narrowProofBox.height >= 100,
    `Expected prominent Live Proof near top at 512px, got ${JSON.stringify(narrowProofBox)}`,
  );

  // Inspector starts collapsed at 512px for clean focus on Proof + Canvas
  assert.equal(
    await narrowPage
      .getByLabel("Toggle inspector")
      .getAttribute("aria-expanded"),
    "false",
  );
  if (process.env.FONTCEL_NARROW_SCREENSHOT) {
    await narrowPage.screenshot({
      path: process.env.FONTCEL_NARROW_SCREENSHOT,
    });
  }

  // Interactive Live Proof + Options drawer at 512px
  await narrowPage.getByRole("button", { name: "Proof options" }).click();
  await narrowPage.getByRole("button", { name: "RTL" }).click();
  assert.equal(
    await narrowPage.getByLabel("Proof text").getAttribute("dir"),
    "rtl",
  );
  await narrowPage.getByRole("button", { name: "RTL" }).click();
  await narrowPage.getByRole("button", { name: "Proof options" }).click();

  // Interactive Manual edit tools toggle at 512px has zero overlap with all 5 tools visible
  await narrowPage.getByLabel("Manual edit tools").click();
  await assertNoOverlap(
    narrowPage,
    ".stage-title",
    "narrow stage header (edit mode)",
  );
  await narrowPage.getByLabel("Pen").click();
  await narrowPage.getByLabel("Select").click();
  await narrowPage.getByLabel("Manual edit tools").click();

  // Open Inspector -> Manual tools -> Delete glyph '!' -> Undo recovery
  await narrowPage.getByLabel("Toggle inspector").click();
  assert.equal(
    await narrowPage
      .getByLabel("Toggle inspector")
      .getAttribute("aria-expanded"),
    "true",
  );
  await narrowPage.locator(".glyph-tile", { hasText: "!" }).first().click();
  await narrowPage.getByText("Manual tools").click();
  const revBeforeGlyphDel = await narrowPage.locator(".rev-tag").textContent();
  await narrowPage.getByRole("button", { name: /Delete glyph !/ }).click();
  await narrowPage.waitForFunction(
    (prev) => document.querySelector(".rev-tag")?.textContent !== prev,
    revBeforeGlyphDel,
  );
  assert.ok(
    !(await tool("read_font", { project_id })).characters.includes("!"),
    "Expected glyph ! to be removed",
  );
  const revAfterGlyphDel = await narrowPage.locator(".rev-tag").textContent();
  await narrowPage.getByLabel("Undo").click();
  await narrowPage.waitForFunction(
    (prev) => document.querySelector(".rev-tag")?.textContent !== prev,
    revAfterGlyphDel,
  );
  assert.ok(
    (await tool("read_font", { project_id })).characters.includes("!"),
    "Expected Undo to restore deleted glyph !",
  );

  // Project actions menu at 512px: create 16-glyph project -> test arrow-key glyph navigation,
  // horizontal strip auto-scroll, filtered-order navigation, input/popover focus guards,
  // then delete (2-step) -> restore from trash.
  await narrowPage.getByLabel("Project actions").click();
  await narrowPage.getByRole("button", { name: "New project" }).click();
  await narrowPage.getByLabel("New project name").fill("Narrow Trash Test");
  await narrowPage.getByLabel("Starter characters").fill("AaBbCcDdEeFfGgHh");
  await narrowPage.getByRole("button", { name: "Create" }).click();
  await narrowPage.waitForFunction(() => {
    const sel = document.querySelector(".project-select");
    return sel?.selectedOptions?.[0]?.textContent?.includes(
      "Narrow Trash Test",
    );
  });
  await narrowPage.getByLabel("Glyph editor for A").waitFor();

  // Click first glyph tile in the narrow 512px strip and step right 13 times (A -> g)
  // across the horizontally overflowing strip; verify auto-scroll keeps active tile visible.
  await narrowPage.locator('.glyph-tile[data-glyph-id="A"]').click();
  const expectedOrder = [
    "a",
    "B",
    "b",
    "C",
    "c",
    "D",
    "d",
    "E",
    "e",
    "F",
    "f",
    "G",
    "g",
  ];
  for (const ch of expectedOrder) {
    await narrowPage.keyboard.press("ArrowRight");
    await narrowPage.getByLabel(`Glyph editor for ${ch}`).waitFor();
  }
  const stripMetrics = await narrowPage.evaluate(() => {
    const grid = document.querySelector(".glyph-grid");
    const tile = document.querySelector('.glyph-tile[data-glyph-id="g"]');
    const gr = grid.getBoundingClientRect();
    const tr = tile.getBoundingClientRect();
    return {
      scrollLeft: grid.scrollLeft,
      gridLeft: gr.left,
      gridRight: gr.right,
      tileLeft: tr.left,
      tileRight: tr.right,
      focusedId: document.activeElement?.getAttribute("data-glyph-id"),
    };
  });
  assert.ok(
    stripMetrics.scrollLeft > 0,
    `Expected 512px horizontal glyph strip to scroll right, got scrollLeft=${stripMetrics.scrollLeft}`,
  );
  assert.ok(
    stripMetrics.tileLeft >= stripMetrics.gridLeft - 1 &&
      stripMetrics.tileRight <= stripMetrics.gridRight + 1,
    `Expected active tile 'g' to stay visible in 512px strip: ${JSON.stringify(stripMetrics)}`,
  );
  assert.equal(
    stripMetrics.focusedId,
    "g",
    "Expected focus inside glyph strip to follow active tile",
  );

  // Step back left once (g -> G)
  await narrowPage.keyboard.press("ArrowLeft");
  await narrowPage.getByLabel("Glyph editor for G").waitFor();

  // Filter glyphs to 'e' (visible order: E, e); arrow keys inside Filter input stay in input,
  // and outside input step strictly through the filtered order (E <-> e).
  const narrowFilter = narrowPage.getByLabel("Filter glyphs");
  await narrowFilter.fill("e");
  await narrowPage.keyboard.press("ArrowLeft");
  await narrowPage.keyboard.press("ArrowRight");
  await narrowPage.getByLabel("Glyph editor for G").waitFor();
  await narrowFilter.blur();
  await narrowPage.keyboard.press("ArrowRight");
  await narrowPage.getByLabel("Glyph editor for E").waitFor();
  await narrowPage.keyboard.press("ArrowRight");
  await narrowPage.getByLabel("Glyph editor for e").waitFor();
  // Clamps at end of filtered list
  await narrowPage.keyboard.press("ArrowRight");
  await narrowPage.getByLabel("Glyph editor for e").waitFor();
  await narrowPage.keyboard.press("ArrowLeft");
  await narrowPage.getByLabel("Glyph editor for E").waitFor();
  // Clear filter again
  await narrowFilter.fill("");
  await narrowFilter.blur();

  // Arrow keys while Project actions popover is open must NOT change the active glyph
  await narrowPage.getByLabel("Project actions").click();
  await narrowPage.keyboard.press("ArrowRight");
  await narrowPage.getByLabel("Glyph editor for E").waitFor();

  await narrowPage.getByRole("button", { name: /Delete project/ }).click();
  await narrowPage.getByRole("button", { name: "Confirm delete" }).click();
  await narrowPage.waitForFunction(() => {
    const sel = document.querySelector(".project-select");
    return !sel?.selectedOptions?.[0]?.textContent?.includes(
      "Narrow Trash Test",
    );
  });
  await narrowPage.getByLabel("Project actions").click();
  await narrowPage.getByText(/Trash \(1\)/).waitFor();
  await narrowPage.getByRole("button", { name: "Restore" }).first().click();
  await narrowPage.waitForFunction(() => {
    const sel = document.querySelector(".project-select");
    return sel?.selectedOptions?.[0]?.textContent?.includes(
      "Narrow Trash Test",
    );
  });
  await narrowPage.close();

  // HTTP /exports/{project_id}/{filename} serves compiled binaries directly
  const dlResp = await fetch(`${base}${exported.download_url}`);
  assert.equal(dlResp.status, 200);
  const dlBytes = Buffer.from(await dlResp.arrayBuffer());
  assert.equal(dlBytes.subarray(0, 4).toString(), "OTTO");

  // 3. Test sandboxed MCP App embed (ui://fontcel/studio.html via AppBridge)
  const resource = await client.readResource({
    uri: "ui://fontcel/studio.html",
  });
  const html = resource.contents[0].text;
  const hostBundle = await Bun.build({
    entrypoints: [path.join(root, "tests/embed-host.js")],
    target: "browser",
    format: "iife",
  });
  assert.ok(hostBundle.success, hostBundle.logs.map(String).join("\n"));
  const hostScript = await hostBundle.outputs[0].text();

  const embedPage = await browser.newPage({
    viewport: { width: 1100, height: 740 },
  });
  embedPage.on("pageerror", (err) => errors.push(err.message));
  const chunkSizes = [];
  await embedPage.exposeFunction("forwardFontcelTool", async (params) => {
    const res = await client.callTool(params);
    if (res.structuredContent?.gzip_base64)
      chunkSizes.push(Buffer.byteLength(JSON.stringify(res)));
    return res;
  });
  await embedPage.setContent("<!doctype html><body></body>");
  await embedPage.addScriptTag({ content: hostScript });
  await embedPage.evaluate(
    async ({ pid, doc }) => {
      await window.mountFontcel({ project: pid, html: doc });
    },
    { pid: project_id, doc: html },
  );

  const frame = embedPage.frameLocator('iframe[title="Embedded Fontcel"]');
  await frame.getByLabel("Glyph editor for H").waitFor();
  await frame.locator(".glyph-tile", { hasText: "O" }).first().click();
  await frame.getByLabel("Glyph editor for O").waitFor();
  await embedPage.waitForFunction(
    (expectedId) => window.latestFontcelContext?.selected_glyph === expectedId,
    beforeO.id,
  );
  const ctx = await embedPage.evaluate(() => window.latestFontcelContext);
  assert.equal(ctx.project_id, project_id);
  assert.equal(ctx.selected_glyph, beforeO.id);
  // Switch the running iframe to a project whose legacy state exceeds 7 MB.
  // Force a real SDK round trip for every chunk and then merge a glyph delta.
  const denseFile = path.join(home, "dense.ttf");
  execFileSync(
    path.join(
      path.dirname(command),
      process.platform === "win32" ? "python.exe" : "python",
    ),
    ["scripts/benchmark_font.py", "320", denseFile],
    { cwd: root, env: { ...process.env, FONTCEL_HOME: home } },
  );
  const dense = await tool("manage_project", {
    action: "import",
    path: denseFile,
  });
  assert.equal(dense.imported_pairs, 102400);
  chunkSizes.length = 0;
  await embedPage.evaluate(
    (pid) => window.showFontcel({ project_id: pid }),
    dense.project_id,
  );
  await frame
    .locator('.glyph-tile[data-glyph-id="uni4F23"]')
    .waitFor({ state: "attached" });
  assert.ok(chunkSizes.length >= 2);
  assert.ok(chunkSizes.every((n) => n < 512 * 1024));
  await tool("apply_edit", {
    project_id: dense.project_id,
    expected_revision: 0,
    label: "Edit dense H",
    operations: [{ op: "metrics", glyph: "H", advance: 727 }],
  });
  await frame
    .locator('.glyph-tile[data-glyph-id="H"]', { hasText: "727" })
    .waitFor();
  await frame.locator('.glyph-tile[data-glyph-id="O"]').click();
  await frame.getByLabel("Glyph editor for O").waitFor();
  await embedPage.close();

  // 3b. Narrow 512x820 sandboxed MCP App embed (simulating Claude Desktop side pane):
  // verify ArrowRight/ArrowLeft in normal view (Edit button visible) after clicking
  // either the selected H glyph tile OR blank canvas, even when focus started in the host composer.
  const narrowEmbed = await browser.newPage({
    viewport: { width: 512, height: 820 },
  });
  narrowEmbed.on("pageerror", (err) => errors.push(err.message));
  await narrowEmbed.exposeFunction("forwardFontcelTool", (params) =>
    client.callTool(params),
  );
  await narrowEmbed.setContent(
    '<!doctype html><body style="margin:0"><textarea id="host-chat" aria-label="Host chat" style="position:fixed;top:0;left:0;width:1px;height:1px;opacity:0"></textarea></body>',
  );
  await narrowEmbed.addScriptTag({ content: hostScript });
  await narrowEmbed.evaluate(
    async ({ pid, doc }) => {
      await window.mountFontcel({ project: pid, html: doc });
    },
    { pid: project_id, doc: html },
  );
  const narrowFrame = narrowEmbed.frameLocator(
    'iframe[title="Embedded Fontcel"]',
  );
  await narrowFrame.getByLabel("Glyph editor for H").waitFor();
  assert.equal(
    await narrowFrame
      .getByLabel("Manual edit tools")
      .getAttribute("aria-pressed"),
    "false",
  );

  // Focus host chat -> click selected H tile -> press ArrowRight -> switches to O
  await narrowEmbed.locator("#host-chat").focus();
  await narrowFrame.locator('.glyph-tile[data-glyph-id="H"]').click();
  await narrowEmbed.keyboard.press("ArrowRight");
  await narrowFrame.getByLabel("Glyph editor for O").waitFor();

  // Focus host chat -> click blank canvas -> press ArrowRight -> switches to 3rd glyph (I or l from parallel agents)
  const thirdGlyph = await narrowFrame
    .locator(".glyph-tile")
    .nth(2)
    .getAttribute("data-glyph-id");
  assert.ok(
    thirdGlyph === "I" || thirdGlyph === "l",
    `Unexpected 3rd glyph: ${thirdGlyph}`,
  );
  await narrowEmbed.locator("#host-chat").focus();
  const embedCanvas = narrowFrame.locator(".glyph-canvas");
  await embedCanvas.click({ position: { x: 12, y: 12 } });
  await narrowEmbed.keyboard.press("ArrowRight");
  await narrowFrame.getByLabel(`Glyph editor for ${thirdGlyph}`).waitFor();

  // Press ArrowLeft -> back to O; Proof text still captures arrow keys; clicking blank canvas restores nav
  await narrowEmbed.keyboard.press("ArrowLeft");
  await narrowFrame.getByLabel("Glyph editor for O").waitFor();
  await narrowFrame.getByLabel("Proof text").focus();
  await narrowEmbed.keyboard.press("ArrowLeft");
  await narrowFrame.getByLabel("Glyph editor for O").waitFor();
  await embedCanvas.click({ position: { x: 12, y: 12 } });
  await embedCanvas.evaluate(
    () =>
      new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)),
      ),
  );
  await narrowEmbed.keyboard.press("ArrowLeft");
  await narrowFrame.getByLabel("Glyph editor for H").waitFor();
  await narrowEmbed.close();

  // 3c. Expanded fullscreen MCP App embed (1280x860) with Claude-style bottom safe-area inset
  //     (safeAreaInsets.bottom = 124 for floating Reply composer):
  //     - Must NOT send size-changed height=680 in fullscreen mode
  //     - With Live proof & Activity collapsed, the left glyph rail extends full height (no cutoff)
  //       with internal scroll clearance, while .stage-bar stays clear above the composer band
  //     - Characters view and Activity rail also extend full height with bottom scroll clearance
  //     - Switching back to inline/0 inset resets --host-bottom cleanly to 0px
  const fullSafeProj = await tool("manage_project", {
    action: "create",
    name: "Fullscreen Safe Area",
    first_character: "A",
  });
  await tool("apply_edit", {
    project_id: fullSafeProj.project_id,
    expected_revision: 0,
    label: "Seed ASCII for scroll rail",
    operations: [{ op: "generate_repertoire", preset: "ascii" }],
  });
  const expandedEmbed = await browser.newPage({
    viewport: { width: 1280, height: 860 },
  });
  expandedEmbed.on("pageerror", (err) => errors.push(err.message));
  await expandedEmbed.exposeFunction("forwardFontcelTool", (params) =>
    client.callTool(params),
  );
  await expandedEmbed.setContent(
    '<!doctype html><body style="margin:0"></body>',
  );
  await expandedEmbed.addScriptTag({ content: hostScript });
  await expandedEmbed.evaluate(
    async ({ pid, doc }) => {
      await window.mountFontcel({
        project: pid,
        html: doc,
        hostContext: {
          displayMode: "fullscreen",
          availableDisplayModes: ["inline", "fullscreen"],
          safeAreaInsets: { top: 0, right: 0, bottom: 124, left: 0 },
        },
      });
    },
    { pid: fullSafeProj.project_id, doc: html },
  );
  const expFrame = expandedEmbed.frameLocator(
    'iframe[title="Embedded Fontcel"]',
  );
  await expFrame.getByLabel("Glyph editor for A").waitFor();

  // Fullscreen must not cap host height via size-changed(680)
  const fsSizes = await expandedEmbed.evaluate(() => window.fontcelSizeEvents);
  assert.equal(
    fsSizes.length,
    0,
    `Expected no inline size-changed notification in fullscreen mode, got ${JSON.stringify(fsSizes)}`,
  );

  // Collapse Live proof & Activity -> glyph rail fills full 860px height, stage-bar clears 124px inset
  await expFrame.getByLabel("Toggle live proof").click();
  await expFrame.getByLabel("Toggle inspector").click();
  await expFrame.getByLabel("Grid").click();
  await expFrame.locator(".canvas-grid-badge").waitFor();
  await expFrame.getByLabel("Nodes").click();
  assert.equal(await expFrame.locator(".node-dot").count(), 0);
  await expFrame.getByLabel("Nodes").click();
  await expFrame.getByLabel("Grid").click();
  const expRailBox = await expFrame.locator(".rail-left").boundingBox();
  const expStageBarBox = await expFrame.locator(".stage-bar").boundingBox();
  assert.ok(
    expRailBox && expRailBox.y + expRailBox.height >= 859,
    `Expected glyph rail to reach full expanded height without cutoff, got ${JSON.stringify(expRailBox)}`,
  );
  assert.ok(
    expStageBarBox && expStageBarBox.y + expStageBarBox.height <= 860 - 124 + 1,
    `Expected stage-bar to clear 124px bottom composer safe area, got ${JSON.stringify(expStageBarBox)}`,
  );
  // Glyph rail scrolls cleanly to the very last glyph (~) with bottom clearance
  const lastTileVis = await expFrame.locator(".glyph-grid").evaluate((grid) => {
    grid.scrollTop = grid.scrollHeight;
    const last = grid.querySelector(".glyph-tile:last-of-type");
    const lastRect = last.getBoundingClientRect();
    return {
      scrollable: grid.scrollHeight > grid.clientHeight,
      lastBottom: lastRect.bottom,
      padBottom: parseFloat(getComputedStyle(grid).paddingBottom),
    };
  });
  assert.ok(
    lastTileVis.scrollable &&
      lastTileVis.padBottom >= 120 &&
      lastTileVis.lastBottom <= 860 - 124 + 2,
    `Expected last glyph tile to scroll clear of bottom safe area, got ${JSON.stringify(lastTileVis)}`,
  );

  // Live proof open in fullscreen keeps Proof input clear above 124px inset while filling to bottom
  await expFrame.getByLabel("Toggle live proof").click();
  const expProofBar = await expFrame.locator(".proof-bar").boundingBox();
  const expProofInput = await expFrame.getByLabel("Proof text").boundingBox();
  assert.ok(
    expProofBar && expProofBar.y + expProofBar.height >= 859,
    `Expected Live proof surface to extend cleanly to bottom edge, got ${JSON.stringify(expProofBar)}`,
  );
  assert.ok(
    expProofInput && expProofInput.y + expProofInput.height <= 860 - 124 + 1,
    `Expected Live proof input clear above 124px composer band, got ${JSON.stringify(expProofInput)}`,
  );
  await expFrame.getByLabel("Toggle live proof").click();

  // Characters view with Live proof collapsed uses full 860px height with bottom scroll clearance
  await expFrame
    .getByRole("button", { name: "Characters", exact: true })
    .click();
  await expFrame.getByLabel("Character coverage").waitFor();
  const expCovBox = await expFrame.locator(".coverage-view").boundingBox();
  const expCovPad = await expFrame
    .locator(".coverage-body")
    .evaluate((el) => parseFloat(getComputedStyle(el).paddingBottom));
  assert.ok(
    expCovBox && expCovBox.y + expCovBox.height >= 859 && expCovPad >= 140,
    `Expected Characters view full height + bottom scroll clearance, got box=${JSON.stringify(expCovBox)} pad=${expCovPad}`,
  );

  // Returning to inline mode with 0 safeAreaInsets resets --host-bottom cleanly to 0px
  // and re-sends size-changed when the host collapses the inline card (Show chat -> Show here)
  await expFrame.getByRole("button", { name: "Editor", exact: true }).click();
  await expandedEmbed.evaluate(() =>
    window.setFontcelHostContext({
      displayMode: "inline",
      safeAreaInsets: { top: 0, right: 0, bottom: 0, left: 0 },
    }),
  );
  await delay(80);
  const resetStageBarBox = await expFrame.locator(".stage-bar").boundingBox();
  assert.ok(
    resetStageBarBox && resetStageBarBox.y + resetStageBarBox.height >= 859,
    `Expected stage-bar to return to bottom edge when safeAreaInsets.bottom resets to 0, got ${JSON.stringify(resetStageBarBox)}`,
  );
  // Simulate Claude "Show chat" (512x820 side pane) -> "Show here" (collapsed 680x97 inline card)
  await expandedEmbed.setViewportSize({ width: 512, height: 820 });
  await delay(60);
  await expandedEmbed.evaluate(() => {
    window.fontcelSizeEvents.length = 0;
  });
  await expandedEmbed.setViewportSize({ width: 680, height: 97 });
  await delay(80);
  const inlineRecoverySizes = await expandedEmbed.evaluate(
    () => window.fontcelSizeEvents,
  );
  assert.ok(
    inlineRecoverySizes.some((s) => s.height === 680),
    `Expected collapsed 97px inline card to re-request 680px via size-changed, got ${JSON.stringify(inlineRecoverySizes)}`,
  );
  // Even at 97px before host resizes, stage keeps a scrollable min-height instead of 0px
  const collapsedStageBox = await expFrame.locator(".stage").boundingBox();
  assert.ok(
    collapsedStageBox && collapsedStageBox.height >= 240,
    `Expected stage to keep >=240px scrollable min-height at 97px fallback, got ${JSON.stringify(collapsedStageBox)}`,
  );
  // Once host honors size-changed(680), canvas fills cleanly
  await expandedEmbed.setViewportSize({ width: 680, height: 680 });
  await delay(80);
  const recoveredCanvasBox = await expFrame
    .locator(".glyph-canvas")
    .boundingBox();
  assert.ok(
    recoveredCanvasBox && recoveredCanvasBox.height >= 350,
    `Expected full canvas once host applies 680px inline height, got ${JSON.stringify(recoveredCanvasBox)}`,
  );
  await expandedEmbed.close();

  // 4. Character coverage viewer: empty/placeholders (with blank space preserved),
  // partial + extra glyphs + live updates, complete set, keyboard nav, and 512px layout.
  const emptyProj = await tool("manage_project", {
    action: "create",
    name: "Empty Coverage",
    characters: "H",
  });
  const covPage = await browser.newPage({
    viewport: { width: 1280, height: 820 },
  });
  covPage.on("pageerror", (err) => errors.push(err.message));
  await covPage.goto(`${base}/?project=${emptyProj.project_id}`);
  await covPage.getByLabel("Active project").waitFor();
  await covPage
    .getByRole("button", { name: "Characters", exact: true })
    .click();
  await covPage.getByLabel("Character coverage").waitFor();

  // Empty project: H is an empty placeholder (not drawn), all ASCII groups shown together
  await covPage.getByText("0 of 95 drawn", { exact: true }).waitFor();
  await covPage.getByText("1 empty", { exact: true }).waitFor();
  await covPage.getByText("94 missing", { exact: true }).waitFor();
  for (const heading of [
    "Uppercase",
    "Lowercase",
    "Numbers",
    "Punctuation & symbols",
  ]) {
    await covPage
      .locator(".coverage-group-head h3", { hasText: heading })
      .waitFor();
  }
  assert.equal(
    await covPage
      .locator('.cov-cell[data-char="H"]')
      .getAttribute("data-state"),
    "placeholder",
  );
  assert.equal(
    await covPage
      .locator('.cov-cell[data-char="A"]')
      .getAttribute("data-state"),
    "missing",
  );
  assert.equal(
    await covPage.locator('.cov-cell[data-char="H"] svg').count(),
    0,
  );
  assert.equal(
    await covPage
      .locator('.cov-cell[data-char="A"] [data-fallback="ui-reference"]')
      .count(),
    1,
  );

  // + Preset (ascii): space is intentionally blank (1 drawn); other 94 placeholders stay empty
  await tool("apply_edit", {
    project_id: emptyProj.project_id,
    expected_revision: 0,
    label: "Generate ASCII placeholders",
    operations: [{ op: "generate_repertoire", preset: "ascii" }],
  });
  await covPage.getByText("1 of 95 drawn", { exact: true }).waitFor();
  await covPage.getByText("94 empty", { exact: true }).waitFor();
  assert.equal(
    await covPage
      .locator('.cov-cell[data-char=" "]')
      .getAttribute("data-state"),
    "drawn",
  );

  // Partial project: drawn H/O/n/o + empty A + extra é outside ASCII
  const partialProj = await tool("manage_project", {
    action: "create",
    name: "Partial Coverage",
    characters: "HOnoAé",
  });
  const partialBuild = await tool("run_glyph_script", {
    project_id: partialProj.project_id,
    expected_revision: 0,
    label: "Draw partial set",
    script: `
for ch, w, h in [("H", 640, 700), ("O", 680, 700), ("n", 560, 510), ("o", 560, 510), ("é", 560, 680)]:
    g = font.glyph(ch, advance=w, clear=True)
    if ch in "Oo":
        g.ring(40, -12, w - 80, h + 24, stem_x=86, stem_y=76)
    else:
        g.rect(60, 0, 88, h)
        g.rect(w - 148, 0, 88, h)
        g.rect(60, h // 2 - 38, w - 120, 76)
        g.remove_overlap()
`,
    include_critique: false,
  });
  await covPage.goto(`${base}/?project=${partialProj.project_id}`);
  await covPage
    .getByRole("button", { name: "Characters", exact: true })
    .click();
  await covPage.getByLabel("Coverage target").selectOption("ascii");
  await covPage.getByText("4 of 95 drawn", { exact: true }).waitFor();
  await covPage.getByText("1 empty", { exact: true }).waitFor();
  await covPage.getByText("90 missing", { exact: true }).waitFor();
  await covPage.getByText("+1 extra in project", { exact: true }).waitFor();

  // Real project outlines use inline SVG paths; extra glyph é is visible in "Also in project"
  assert.ok(
    (await covPage.locator('.cov-cell[data-char="H"] svg path').count()) >= 1,
    "Drawn glyph H must render its real SVG outline",
  );
  assert.equal(
    await covPage
      .locator('.cov-cell[data-char="H"] [data-fallback="ui-reference"]')
      .count(),
    0,
  );
  assert.ok(
    (await covPage
      .locator('.coverage-group-extra .cov-cell[data-char="é"] svg path')
      .count()) >= 1,
    "Extra glyph é must render in Also in project with its real outline",
  );

  // Clicking a missing cell inspects it non-destructively (no revision bump until Add is clicked)
  const revBeforeMissingClick = await covPage.locator(".rev-tag").textContent();
  await covPage.locator('.cov-cell[data-char="+"]').click();
  await covPage.getByLabel("Selected missing character").waitFor();
  assert.equal(
    await covPage.locator(".rev-tag").textContent(),
    revBeforeMissingClick,
  );
  await covPage.getByRole("button", { name: "Add +" }).click();
  await covPage
    .locator('.cov-cell[data-char="+"][data-state="placeholder"]')
    .waitFor();
  await covPage.getByText("2 empty", { exact: true }).waitFor();

  // Drawing + via agent/MCP live-updates coverage from placeholder -> drawn with real SVG
  const revAfterAdd = partialBuild.revision + 1;
  await tool("run_glyph_script", {
    project_id: partialProj.project_id,
    expected_revision: revAfterAdd,
    label: "Draw plus",
    script: `
g = font.glyph("+", advance=540, clear=True)
g.rect(230, 120, 80, 380)
g.rect(80, 270, 380, 80)
g.remove_overlap()
`,
    include_critique: false,
  });
  await covPage
    .locator('.cov-cell[data-char="+"][data-state="drawn"] svg path')
    .waitFor();
  await covPage.getByText("5 of 95 drawn", { exact: true }).waitFor();

  // Filter pills
  await covPage.getByRole("button", { name: /^Drawn \(/ }).click();
  assert.equal(
    await covPage.locator('.cov-cell[data-state="missing"]').count(),
    0,
  );
  assert.equal(
    await covPage.locator('.cov-cell[data-state="placeholder"]').count(),
    0,
  );
  await covPage.getByRole("button", { name: /^Missing & empty \(/ }).click();
  assert.equal(
    await covPage.locator('.cov-cell[data-state="drawn"]').count(),
    0,
  );
  await covPage.getByRole("button", { name: /^All \(/ }).click();

  // Keyboard navigation in Characters grid + Enter opens Editor + normal Editor arrow nav preserved
  const cellA = covPage.locator('.cov-cell[data-char="A"]');
  await cellA.focus();
  await covPage.keyboard.press("ArrowRight");
  assert.equal(
    await covPage.evaluate(() =>
      document.activeElement?.getAttribute("data-char"),
    ),
    "B",
  );
  await covPage.keyboard.press("ArrowDown");
  const downChar = await covPage.evaluate(() =>
    document.activeElement?.getAttribute("data-char"),
  );
  assert.notEqual(downChar, "B", "ArrowDown should move to the next row");
  await covPage.keyboard.press("Home");
  assert.equal(
    await covPage.evaluate(() =>
      document.activeElement?.getAttribute("data-char"),
    ),
    "A",
  );
  await covPage.locator('.cov-cell[data-char="O"]').focus();
  await covPage.keyboard.press("Enter");
  await covPage.getByLabel("Glyph editor for O").waitFor();
  await covPage.keyboard.press("ArrowLeft");
  await covPage.getByLabel("Glyph editor for H").waitFor();

  // Escape from Characters view returns to Editor
  await covPage
    .getByRole("button", { name: "Characters", exact: true })
    .click();
  await covPage.getByLabel("Character coverage").waitFor();
  await covPage.locator('.cov-cell[data-char="A"]').focus();
  await covPage.keyboard.press("Escape");
  await covPage.getByLabel("Glyph editor for H").waitFor();

  // Complete 95/95 ASCII set
  const asciiChars = Array.from({ length: 95 }, (_, i) =>
    String.fromCharCode(32 + i),
  ).join("");
  const fullProj = await tool("manage_project", {
    action: "create",
    name: "Complete ASCII",
    characters: asciiChars,
  });
  await tool("run_glyph_script", {
    project_id: fullProj.project_id,
    expected_revision: 0,
    label: "Draw all 94 visible ASCII",
    script: `
for code in range(33, 127):
    g = font.glyph(chr(code), advance=600, clear=True)
    g.rect(80, 0, 90, 680)
`,
    include_critique: false,
  });
  await covPage.goto(`${base}/?project=${fullProj.project_id}`);
  await covPage
    .getByRole("button", { name: "Characters", exact: true })
    .click();
  await covPage.getByText("95 of 95 drawn", { exact: true }).waitFor();
  await covPage
    .getByText("Complete in Basic Latin (ASCII)", { exact: true })
    .waitFor();
  await covPage.getByRole("button", { name: "Missing & empty (0)" }).waitFor();

  // Custom text target checks pasted worksheet characters immediately
  await covPage.getByLabel("Coverage target").selectOption("custom");
  await covPage.getByLabel("Custom coverage text").fill("H°×÷");
  await covPage.getByText("1 of 4 drawn", { exact: true }).waitFor();
  await covPage.getByText("3 missing", { exact: true }).waitFor();
  await covPage
    .locator('.cov-cell[data-char="°"][data-state="missing"]')
    .waitFor();

  // Proof options expose calt (default on) alongside dynamic compiled feature pills
  await covPage.getByRole("button", { name: "Editor", exact: true }).click();
  await covPage.getByRole("button", { name: "Proof options" }).click();
  const caltPill = covPage.getByRole("button", { name: "calt", exact: true });
  await caltPill.waitFor();
  assert.equal(await caltPill.getAttribute("aria-pressed"), "true");

  // Duplicate drawn glyph 'A' as alternate twice + generate cyclic calt shuffler in FEA tab
  await covPage.locator('.glyph-tile[data-glyph-id="A"]').click();
  await covPage.getByLabel("Glyph editor for A").waitFor();
  await covPage.getByText("Manual tools").click();
  await covPage.getByLabel("Glyph name").waitFor();
  await covPage.getByLabel("Glyph unicodes").waitFor();
  const dupBtn = covPage.getByRole("button", {
    name: "+ Duplicate as alternate",
  });
  const waitCovRev = async () => {
    const before = await covPage.locator(".rev-tag").textContent();
    return () =>
      covPage.waitForFunction(
        (prev) => document.querySelector(".rev-tag")?.textContent !== prev,
        before,
      );
  };
  let waitDup = await waitCovRev();
  await dupBtn.click();
  await waitDup();
  waitDup = await waitCovRev();
  await dupBtn.click();
  await waitDup();
  await covPage.getByRole("tab", { name: "FEA" }).click();
  waitDup = await waitCovRev();
  await covPage.getByRole("button", { name: "Build calt shuffler" }).click();
  await waitDup();
  const feaVal = await covPage.getByLabel("OpenType FEA source").inputValue();
  assert.ok(
    feaVal.includes("feature calt") && feaVal.includes("FC_shuf_v1"),
    `Expected generated calt shuffler FEA, got: ${feaVal}`,
  );
  await covPage.close();

  // Responsive narrow 512x820 check in Characters view (zero overlap, zero overflow),
  // plus VS Code-style Live Proof toggle (preserving content & settings across hide/reopen
  // and Editor<->Characters switches) and inline-widget (680x680) + wide-side-pane (860x760)
  // Activity sidebar visibility.
  const narrowCov = await browser.newPage({
    viewport: { width: 512, height: 820 },
  });
  narrowCov.on("pageerror", (err) => errors.push(err.message));
  await narrowCov.goto(`${base}/?project=${partialProj.project_id}`);
  await narrowCov
    .getByRole("button", { name: "Characters", exact: true })
    .click();
  await narrowCov.getByLabel("Character coverage").waitFor();
  await assertNoOverlap(
    narrowCov,
    ".topbar",
    "512px topbar in Characters view",
  );
  await assertNoOverlap(narrowCov, ".coverage-head", "512px coverage header");
  const covOverflow = await narrowCov.evaluate(
    () =>
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth,
  );
  assert.ok(
    covOverflow <= 1,
    `Expected no horizontal overflow at 512px in Characters view, got ${covOverflow}px`,
  );

  // Configure custom proof text + settings (28px, dark, RTL, smcp), hide Live proof,
  // verify Characters reclaims vertical space, switch views, reopen via topbar toggle,
  // and verify every proof setting and text value is preserved.
  const nProofInput = narrowCov.getByLabel("Proof text");
  await nProofInput.fill("HAMBURGEFONTS");
  await narrowCov.getByRole("button", { name: "28px" }).click();
  await narrowCov.getByLabel("Switch to dark proof").click();
  await narrowCov.getByRole("button", { name: "Proof options" }).click();
  await narrowCov.getByRole("button", { name: "RTL" }).click();
  await narrowCov.getByRole("button", { name: "smcp", exact: true }).click();
  assert.equal(await nProofInput.getAttribute("dir"), "rtl");

  const covBoxExpanded = await narrowCov
    .locator(".coverage-view")
    .boundingBox();
  const proofToggle512 = narrowCov.getByLabel("Toggle live proof");
  assert.equal(await proofToggle512.getAttribute("aria-expanded"), "true");
  await narrowCov.getByLabel("Hide live proof").click();
  assert.equal(await proofToggle512.getAttribute("aria-expanded"), "false");
  assert.equal(await narrowCov.locator(".proof-bar").isVisible(), false);
  const covBoxCollapsed = await narrowCov
    .locator(".coverage-view")
    .boundingBox();
  assert.ok(
    covBoxCollapsed &&
      covBoxExpanded &&
      covBoxCollapsed.height > covBoxExpanded.height + 80,
    `Expected hiding Live proof to reclaim vertical space for Characters (${covBoxExpanded?.height} -> ${covBoxCollapsed?.height})`,
  );

  // Switch Characters -> Editor -> Characters while hidden, then reopen via topbar toggle
  await narrowCov.getByRole("button", { name: "Editor", exact: true }).click();
  assert.equal(await narrowCov.locator(".proof-bar").isVisible(), false);
  await narrowCov
    .getByRole("button", { name: "Characters", exact: true })
    .click();
  await proofToggle512.click();
  assert.equal(await proofToggle512.getAttribute("aria-expanded"), "true");
  assert.equal(await narrowCov.locator(".proof-bar").isVisible(), true);
  assert.equal(await nProofInput.inputValue(), "HAMBURGEFONTS");
  assert.equal(await nProofInput.getAttribute("dir"), "rtl");
  assert.equal(
    await narrowCov
      .locator(".proof-bar")
      .evaluate((el) => el.classList.contains("proof-dark")),
    true,
  );
  assert.equal(
    await narrowCov
      .getByRole("button", { name: "28px" })
      .evaluate((el) => el.classList.contains("active")),
    true,
  );
  assert.equal(
    await narrowCov
      .getByRole("button", { name: "smcp", exact: true })
      .getAttribute("aria-pressed"),
    "true",
  );

  // At 512px narrow side pane, toggling Inspector opens a visibly on-screen drawer
  await narrowCov.getByLabel("Toggle inspector").click();
  const drawerBox512 = await narrowCov.locator(".rail-right").boundingBox();
  assert.ok(
    drawerBox512 &&
      drawerBox512.y >= 0 &&
      drawerBox512.y < 140 &&
      drawerBox512.width >= 240 &&
      drawerBox512.x + drawerBox512.width <= 513,
    `Expected 512px Inspector drawer visible on-screen, got ${JSON.stringify(drawerBox512)}`,
  );
  await narrowCov.getByLabel("Close inspector").click();
  assert.equal(await narrowCov.locator(".rail-right").isVisible(), false);

  await narrowCov.locator('.cov-cell[data-char="O"]').click();
  await narrowCov.getByLabel("Glyph editor for O").waitFor();
  await narrowCov.close();

  // Claude inline widget (680x680) + wider side pane (860x760):
  // Activity/Inspector toggle MUST immediately show/hide Activity inside the viewport
  // (never pushed offscreen below the fold), and topbar/Characters stay uncluttered.
  const inlinePage = await browser.newPage({
    viewport: { width: 680, height: 680 },
  });
  inlinePage.on("pageerror", (err) => errors.push(err.message));
  await inlinePage.goto(`${base}/?project=${partialProj.project_id}`);
  await inlinePage.getByLabel("Active project").waitFor();
  await assertNoOverlap(inlinePage, ".topbar", "680px inline topbar");
  await assertNoOverlap(
    inlinePage,
    ".proof-controls",
    "680px inline proof controls",
  );
  await assertNoOverlap(inlinePage, ".stage-bar", "680px inline stage bar");
  await inlinePage.getByLabel("Nodes").click();
  await inlinePage.getByLabel("Grid").click();
  assert.equal(await inlinePage.locator(".node-dot").count(), 0);
  assert.equal(await inlinePage.locator(".font-grid-layer").count(), 1);
  await inlinePage.getByLabel("Nodes").click();
  await inlinePage.getByLabel("Grid").click();
  assert.equal(
    await inlinePage
      .getByLabel("Toggle inspector")
      .getAttribute("aria-expanded"),
    "false",
  );
  await inlinePage.getByLabel("Toggle inspector").click();
  assert.equal(
    await inlinePage
      .getByLabel("Toggle inspector")
      .getAttribute("aria-expanded"),
    "true",
  );
  const inlineRailBox = await inlinePage.locator(".rail-right").boundingBox();
  const inlineActBox = await inlinePage.getByLabel("Activity").boundingBox();
  assert.ok(
    inlineRailBox &&
      inlineRailBox.y >= 0 &&
      inlineRailBox.y < 260 &&
      inlineRailBox.height >= 350 &&
      inlineRailBox.x + inlineRailBox.width <= 681,
    `Expected 680x680 inline Activity sidebar visible inside viewport, got ${JSON.stringify(inlineRailBox)}`,
  );
  assert.ok(
    inlineActBox && inlineActBox.y >= 0 && inlineActBox.y + 20 < 680,
    `Expected Activity panel content visibly on-screen in 680x680 inline widget, got ${JSON.stringify(inlineActBox)}`,
  );
  await inlinePage.getByLabel("Toggle inspector").click();
  assert.equal(await inlinePage.locator(".rail-right").isVisible(), false);

  // Switch to Characters at 680x680, verify zero overlap & hide/reopen Live proof
  await inlinePage
    .getByRole("button", { name: "Characters", exact: true })
    .click();
  await inlinePage.getByLabel("Character coverage").waitFor();
  await assertNoOverlap(
    inlinePage,
    ".coverage-head",
    "680px Characters header",
  );
  const inlineCovBefore = await inlinePage
    .locator(".coverage-view")
    .boundingBox();
  await inlinePage.getByLabel("Toggle live proof").click();
  const inlineCovAfter = await inlinePage
    .locator(".coverage-view")
    .boundingBox();
  assert.ok(
    inlineCovAfter &&
      inlineCovBefore &&
      inlineCovAfter.height > inlineCovBefore.height + 80,
    `Expected hiding Live proof in 680px Characters to grow coverage area (${inlineCovBefore?.height} -> ${inlineCovAfter?.height})`,
  );
  // Toggling Activity in 680px Characters also opens right inside the viewport
  await inlinePage.getByLabel("Toggle inspector").click();
  const inlineCovRail = await inlinePage.locator(".rail-right").boundingBox();
  assert.ok(
    inlineCovRail && inlineCovRail.y >= 0 && inlineCovRail.y < 140,
    `Expected Activity visible in 680px Characters view, got ${JSON.stringify(inlineCovRail)}`,
  );
  await inlinePage.close();

  // Wider side pane (860x760): single-row uncluttered topbar + panel toggles
  const wideSide = await browser.newPage({
    viewport: { width: 860, height: 760 },
  });
  wideSide.on("pageerror", (err) => errors.push(err.message));
  await wideSide.goto(`${base}/?project=${partialProj.project_id}`);
  await wideSide.getByLabel("Active project").waitFor();
  await assertNoOverlap(wideSide, ".topbar", "860px wide side-pane topbar");
  const wideTopbarBox = await wideSide.locator(".topbar").boundingBox();
  assert.ok(
    wideTopbarBox && wideTopbarBox.height <= 60,
    `Expected clean single-row topbar at 860px, got height=${wideTopbarBox?.height}`,
  );
  assert.equal(
    await wideSide.getByLabel("Toggle inspector").getAttribute("aria-expanded"),
    "true",
  );
  await wideSide.getByLabel("Toggle inspector").click();
  assert.equal(await wideSide.locator(".rail-right").isVisible(), false);
  await wideSide.getByLabel("Toggle inspector").click();
  assert.equal(await wideSide.locator(".rail-right").isVisible(), true);
  await wideSide.close();

  // Compare revisions view: desktop (1280x800) & narrow side pane (512x720)
  const cmpProj = (
    await client.callTool({
      name: "manage_project",
      arguments: { action: "create", name: "CompareUITest", characters: "HO" },
    })
  ).structuredContent;
  await client.callTool({
    name: "run_glyph_script",
    arguments: {
      project_id: cmpProj.project_id,
      expected_revision: 0,
      label: "Draw HO",
      script:
        'h = font.glyph("H", advance=620, clear=True); h.rect(60, 0, 88, 700); h.rect(472, 0, 88, 700); h.rect(60, 312, 480, 76); h.remove_overlap(); o = font.glyph("O", advance=660, clear=True); o.ring(40, -10, 580, 720, stem_x=88, stem_y=76)',
    },
  });
  await client.callTool({
    name: "apply_edit",
    arguments: {
      project_id: cmpProj.project_id,
      expected_revision: 1,
      label: "Widen H",
      operations: [{ op: "metrics", glyph: "H", advance: 700 }],
    },
  });

  const cmpPage = await browser.newPage({
    viewport: { width: 1280, height: 800 },
  });
  cmpPage.on("pageerror", (err) => errors.push(err.message));
  await cmpPage.goto(`${base}/?project=${cmpProj.project_id}`);
  await cmpPage.getByLabel("Active project").waitFor();
  await cmpPage.locator(".activity-compare-btn").click();
  await cmpPage.locator(".compare-view").waitFor();
  await cmpPage.locator(".compare-glyph-row").first().waitFor();
  assert.match(
    await cmpPage.locator(".compare-glyph-row").first().innerText(),
    /adv 620→700 \(\+80\)/,
  );
  // Toggle Side by side <-> Overlay specimen preview
  await cmpPage
    .getByRole("button", { name: "Side by side", exact: true })
    .click();
  await cmpPage.locator(".compare-side-grid").waitFor();
  await cmpPage.getByRole("button", { name: "Overlay", exact: true }).click();
  await cmpPage.locator(".compare-overlay").waitFor();
  // Clicking a changed glyph row returns to Editor on that glyph
  await cmpPage.locator(".compare-glyph-row").first().click();
  await cmpPage.locator(".glyph-canvas").waitFor();
  await cmpPage.close();

  const cmpNarrow = await browser.newPage({
    viewport: { width: 512, height: 720 },
  });
  cmpNarrow.on("pageerror", (err) => errors.push(err.message));
  await cmpNarrow.goto(`${base}/?project=${cmpProj.project_id}`);
  await cmpNarrow.getByLabel("Active project").waitFor();
  await cmpNarrow.getByLabel("Project actions").click();
  await cmpNarrow.getByRole("button", { name: "Compare revisions" }).click();
  await cmpNarrow.locator(".compare-view").waitFor();
  await cmpNarrow.locator(".compare-glyph-row").first().waitFor();
  const cmpOverflow = await cmpNarrow.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  assert.ok(
    cmpOverflow <= 1,
    `Expected no horizontal overflow in 512px Compare view, got ${cmpOverflow}px`,
  );
  await cmpNarrow.close();

  // Compare fonts (multi-project side-by-side): MathMigo Sans A / B / C,
  // missing/undrawn glyph indicators, unavailable states, and narrow 512px layout
  const mmA = (
    await client.callTool({
      name: "manage_project",
      arguments: {
        action: "create",
        name: "MathMigo Sans A",
        characters: "HOnoZ",
      },
    })
  ).structuredContent;
  await client.callTool({
    name: "run_glyph_script",
    arguments: {
      project_id: mmA.project_id,
      expected_revision: 0,
      label: "Draw MathMigo A",
      script: `
font.set_metrics(ascender=750, cap_height=700, x_height=520, descender=-230)
font.set_preview("HOno")
h = font.glyph("H", advance=640, clear=True); h.rect(60, 0, 86, 700); h.rect(494, 0, 86, 700); h.rect(60, 310, 520, 76); h.remove_overlap()
o = font.glyph("O", advance=680, clear=True); o.ring(40, -10, 600, 720, stem_x=86, stem_y=76)
n = font.glyph("n", advance=560, clear=True); n.rect(60, 0, 80, 520); n.rect(420, 0, 80, 520); n.rect(60, 440, 440, 80); n.remove_overlap()
lo = font.glyph("o", advance=560, clear=True); lo.ring(40, -10, 480, 530, stem_x=80, stem_y=70)
`,
    },
  });

  const mmB = (
    await client.callTool({
      name: "manage_project",
      arguments: {
        action: "create",
        name: "MathMigo Sans B",
        characters: "HOnoQ",
      },
    })
  ).structuredContent;
  await client.callTool({
    name: "run_glyph_script",
    arguments: {
      project_id: mmB.project_id,
      expected_revision: 0,
      label: "Draw MathMigo B (wider + Q)",
      script: `
font.set_metrics(ascender=740, cap_height=700, x_height=530, descender=-210)
font.set_preview("HOno")
h = font.glyph("H", advance=780, clear=True); h.rect(50, 0, 120, 700); h.rect(610, 0, 120, 700); h.rect(50, 300, 680, 96); h.remove_overlap()
o = font.glyph("O", advance=820, clear=True); o.ring(40, -10, 740, 720, stem_x=118, stem_y=96)
n = font.glyph("n", advance=680, clear=True); n.rect(50, 0, 110, 530); n.rect(520, 0, 110, 530); n.rect(50, 430, 580, 100); n.remove_overlap()
lo = font.glyph("o", advance=680, clear=True); lo.ring(40, -10, 600, 540, stem_x=108, stem_y=90)
q = font.glyph("Q", advance=820, clear=True); q.ring(40, -10, 740, 720, stem_x=118, stem_y=96); q.rect(500, -80, 200, 120); q.remove_overlap()
`,
    },
  });

  const mmC = (
    await client.callTool({
      name: "manage_project",
      arguments: {
        action: "create",
        name: "MathMigo Sans C",
        characters: "HOnoQZ",
      },
    })
  ).structuredContent;
  await client.callTool({
    name: "run_glyph_script",
    arguments: {
      project_id: mmC.project_id,
      expected_revision: 0,
      label: "Draw MathMigo C (condensed + QZ)",
      script: `
font.set_metrics(ascender=760, cap_height=700, x_height=510, descender=-230)
font.set_preview("HOno")
h = font.glyph("H", advance=500, clear=True); h.rect(40, 0, 72, 700); h.rect(388, 0, 72, 700); h.rect(40, 315, 420, 68); h.remove_overlap()
o = font.glyph("O", advance=520, clear=True); o.ring(35, -10, 450, 720, stem_x=72, stem_y=66)
n = font.glyph("n", advance=440, clear=True); n.rect(40, 0, 68, 510); n.rect(332, 0, 68, 510); n.rect(40, 442, 360, 68); n.remove_overlap()
lo = font.glyph("o", advance=440, clear=True); lo.ring(35, -10, 370, 520, stem_x=68, stem_y=62)
q = font.glyph("Q", advance=520, clear=True); q.ring(35, -10, 450, 720, stem_x=72, stem_y=66); q.rect(300, -70, 160, 100); q.remove_overlap()
z = font.glyph("Z", advance=480, clear=True); z.rect(40, 630, 400, 70); z.rect(40, 0, 400, 70); z.rect(190, 70, 100, 560); z.remove_overlap()
`,
    },
  });

  const mmEmpty = (
    await client.callTool({
      name: "manage_project",
      arguments: {
        action: "create",
        name: "MathMigo Empty",
        characters: "HO",
      },
    })
  ).structuredContent;

  const mmBroken = (
    await client.callTool({
      name: "manage_project",
      arguments: {
        action: "create",
        name: "MathMigo Broken",
        characters: "H",
      },
    })
  ).structuredContent;
  await client.callTool({
    name: "run_glyph_script",
    arguments: {
      project_id: mmBroken.project_id,
      expected_revision: 0,
      label: "Draw H with broken FEA to test unavailable preview",
      include_critique: false,
      script:
        'h = font.glyph("H", advance=620, clear=True); h.rect(60, 0, 86, 700); h.rect(474, 0, 86, 700); h.rect(60, 310, 500, 76); h.remove_overlap(); font.set_features("feature brok { invalid_keyword ???; } brok;")',
    },
  });

  // Desktop 1280x800: Compare Fonts A / B / C side by side
  const fcPage = await browser.newPage({
    viewport: { width: 1280, height: 800 },
  });
  fcPage.on("pageerror", (err) => errors.push(err.message));
  await fcPage.goto(`${base}/?project=${mmA.project_id}`);
  await fcPage.getByLabel("Active project").waitFor();
  await fcPage
    .getByRole("navigation", { name: "Workspace view" })
    .getByRole("button", { name: "Compare", exact: true })
    .click();
  await fcPage.locator(".fcompare-view").waitFor();

  // Auto-selects MathMigo Sans A, B, and C in exact A -> B -> C order
  await fcPage
    .locator(
      `.fcompare-card[data-project-id="${mmC.project_id}"] .fcompare-sample[data-preview-status="ready"]`,
    )
    .waitFor();
  const initialCardIds = await fcPage
    .locator(".fcompare-card")
    .evaluateAll((els) => els.map((el) => el.getAttribute("data-project-id")));
  assert.deepEqual(initialCardIds, [
    mmA.project_id,
    mmB.project_id,
    mmC.project_id,
  ]);

  // All 3 cards sit side by side on desktop and use distinct @font-face families without fallback
  const cardBoxes = await fcPage.locator(".fcompare-card").evaluateAll((els) =>
    els.map((el) => {
      const r = el.getBoundingClientRect();
      const s = el.querySelector(".fcompare-sample");
      return {
        x: Math.round(r.x),
        y: Math.round(r.y),
        fontFamily: s ? s.style.fontFamily : "",
        fontSize: s ? getComputedStyle(s).fontSize : "",
      };
    }),
  );
  assert.equal(cardBoxes.length, 3);
  assert.ok(
    cardBoxes[0].x < cardBoxes[1].x && cardBoxes[1].x < cardBoxes[2].x,
    `Expected A/B/C side by side on 1280px desktop, got ${JSON.stringify(cardBoxes)}`,
  );
  for (const box of cardBoxes) {
    assert.ok(
      box.fontFamily.includes("FontcelCmp_") &&
        !box.fontFamily.includes("sans-serif"),
      `Expected isolated @font-face with no silent sans-serif fallback, got ${box.fontFamily}`,
    );
  }
  assert.equal(cardBoxes[0].fontSize, cardBoxes[1].fontSize);
  assert.equal(cardBoxes[1].fontSize, cardBoxes[2].fontSize);

  // Set shared font size to 72px on the common "HOno" sample first to verify
  // all 3 real fonts render with distinct widths (C condensed < A regular < B wide)
  await fcPage.getByRole("button", { name: "72", exact: true }).click();
  await fcPage
    .locator(
      `.fcompare-card[data-project-id="${mmA.project_id}"] .fcompare-sample[data-font-size="72"]`,
    )
    .waitFor();

  const cardState = async (pid) =>
    fcPage
      .locator(`.fcompare-card[data-project-id="${pid}"]`)
      .evaluate((card) => {
        const sample = card.querySelector(".fcompare-sample");
        const firstRun = card.querySelector(".fcompare-run");
        const missing = Array.from(
          card.querySelectorAll(
            '[data-glyph-state="missing"] .fcompare-chip-char',
          ),
        ).map((n) => n.textContent);
        const placeholder = Array.from(
          card.querySelectorAll(
            '[data-glyph-state="placeholder"] .fcompare-chip-char',
          ),
        ).map((n) => n.textContent);
        return {
          fontSize: sample ? getComputedStyle(sample).fontSize : "",
          firstRunText: firstRun?.textContent ?? "",
          runWidth: firstRun
            ? Math.round(firstRun.getBoundingClientRect().width)
            : 0,
          missing,
          placeholder,
          footer: card.querySelector(".fcompare-card-foot")?.textContent ?? "",
        };
      });

  const baseA = await cardState(mmA.project_id);
  const baseB = await cardState(mmB.project_id);
  const baseC = await cardState(mmC.project_id);
  assert.equal(baseA.fontSize, "72px");
  assert.equal(baseB.fontSize, "72px");
  assert.equal(baseC.fontSize, "72px");
  assert.ok(
    baseC.runWidth < baseA.runWidth && baseA.runWidth < baseB.runWidth,
    `Expected distinct font widths on shared "HOno" C < A < B, got C=${baseC.runWidth} A=${baseA.runWidth} B=${baseB.runWidth}`,
  );

  // Edit shared sample text with covered, undrawn placeholder (Z in A), and missing (Q in A, π in all)
  const sampleInput = fcPage.getByLabel("Comparison sample text");
  await sampleInput.fill("HOno Q Z π");

  const stA = await cardState(mmA.project_id);
  const stB = await cardState(mmB.project_id);
  const stC = await cardState(mmC.project_id);
  assert.equal(stA.firstRunText, "HOno ");
  assert.equal(stB.firstRunText, "HOno Q ");
  assert.equal(stC.firstRunText, "HOno Q Z ");
  assert.deepEqual(stA.missing, ["Q", "π"]);
  assert.deepEqual(stA.placeholder, ["Z"]);
  assert.match(stA.footer, /Missing: Q π \(not substituted\)/);
  assert.match(stA.footer, /Undrawn: Z/);
  assert.deepEqual(stB.missing, ["Z", "π"]);
  assert.deepEqual(stB.placeholder, []);
  assert.deepEqual(stC.missing, ["π"]);
  assert.deepEqual(stC.placeholder, []);

  // Add MathMigo Empty and MathMigo Broken via searchable picker and verify explicit unavailable states
  await fcPage.getByLabel("Select fonts to compare").click();
  await fcPage.getByLabel("Filter projects").fill("MathMigo");
  await fcPage
    .locator(".fcompare-option", { hasText: "MathMigo Empty" })
    .click();
  await fcPage
    .locator(".fcompare-option", { hasText: "MathMigo Broken" })
    .click();
  await fcPage.keyboard.press("Escape");

  await fcPage
    .locator(
      `.fcompare-card[data-project-id="${mmEmpty.project_id}"] .fcompare-unavailable`,
    )
    .waitFor();
  await fcPage
    .locator(
      `.fcompare-card[data-project-id="${mmBroken.project_id}"] .fcompare-unavailable`,
    )
    .waitFor();
  assert.match(
    await fcPage
      .locator(
        `.fcompare-card[data-project-id="${mmEmpty.project_id}"] .fcompare-unavailable`,
      )
      .innerText(),
    /No drawn glyphs yet/,
  );
  assert.match(
    await fcPage
      .locator(
        `.fcompare-card[data-project-id="${mmBroken.project_id}"] .fcompare-unavailable`,
      )
      .innerText(),
    /Preview unavailable/,
  );
  // Neither unavailable card renders fallback sample text
  assert.equal(
    await fcPage
      .locator(
        `.fcompare-card[data-project-id="${mmEmpty.project_id}"] .fcompare-sample`,
      )
      .count(),
    0,
  );
  assert.equal(
    await fcPage
      .locator(
        `.fcompare-card[data-project-id="${mmBroken.project_id}"] .fcompare-sample`,
      )
      .count(),
    0,
  );

  // Toggle Stacked layout, Dark surface, and Revisions mode, then open MathMigo Sans B in Editor
  await fcPage.getByRole("button", { name: "Stacked" }).click();
  await fcPage.locator(".fcompare-grid-stacked").waitFor();
  await fcPage.getByLabel("Dark surface").click();
  await fcPage.locator(".fcompare-view.fcompare-dark").waitFor();
  await fcPage.getByRole("button", { name: "Revisions", exact: true }).click();
  await fcPage.locator(".compare-view").waitFor();
  await fcPage.getByRole("button", { name: "Fonts", exact: true }).click();
  await fcPage.locator(".fcompare-view").waitFor();
  await fcPage
    .locator(
      `.fcompare-card[data-project-id="${mmB.project_id}"] .fcompare-edit-btn`,
    )
    .click();
  await fcPage.locator(".glyph-canvas").waitFor();
  await fcPage.waitForFunction(
    (expectedId) =>
      document.querySelector('select[aria-label="Active project"]')?.value ===
      expectedId,
    mmB.project_id,
  );
  assert.equal(
    await fcPage.getByLabel("Active project").inputValue(),
    mmB.project_id,
  );
  await fcPage.close();

  // Narrow 512x760 (Claude side pane): verify zero topbar overlap, zero overflow, stacked A/B/C cards
  const fcNarrow = await browser.newPage({
    viewport: { width: 512, height: 760 },
  });
  fcNarrow.on("pageerror", (err) => errors.push(err.message));
  await fcNarrow.goto(`${base}/?project=${mmA.project_id}`);
  await fcNarrow.getByLabel("Active project").waitFor();
  await fcNarrow
    .getByRole("navigation", { name: "Workspace view" })
    .getByRole("button", { name: "Compare", exact: true })
    .click();
  await fcNarrow.locator(".fcompare-view").waitFor();
  await fcNarrow
    .locator(
      `.fcompare-card[data-project-id="${mmC.project_id}"] .fcompare-sample[data-preview-status="ready"]`,
    )
    .waitFor();
  await assertNoOverlap(
    fcNarrow,
    ".topbar",
    "button, select",
    "512px topbar in Compare Fonts view",
  );
  const fcNarrowOverflow = await fcNarrow.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  assert.ok(
    fcNarrowOverflow <= 1,
    `Expected no horizontal overflow in 512px Compare Fonts view, got ${fcNarrowOverflow}px`,
  );
  const narrowCardXs = await fcNarrow
    .locator(".fcompare-card")
    .evaluateAll((els) =>
      els.map((el) => Math.round(el.getBoundingClientRect().x)),
    );
  assert.equal(narrowCardXs.length, 3);
  assert.equal(narrowCardXs[0], narrowCardXs[1]);
  assert.equal(narrowCardXs[1], narrowCardXs[2]);
  await fcNarrow.keyboard.press("Escape");
  await fcNarrow.locator(".glyph-canvas").waitFor();
  await fcNarrow.close();

  // Imported fonts in Compare Fonts, standalone and inside the sandboxed MCP App
  // embed: an imported TTF project must render next to the drawn MathMigo fonts
  // (it was stuck at "Loading font preview…" when one slow import held the batch).
  const importedFont = await tool("manage_project", {
    action: "import",
    path: path.join(root, "tests/fixtures/linden-source.ttf"),
  });
  const importedId = importedFont.project_id;
  const addImportedToCompare = async (scope, reselect = false) => {
    await scope
      .getByRole("navigation", { name: "Workspace view" })
      .getByRole("button", { name: "Compare", exact: true })
      .click();
    await scope.locator(".fcompare-view").waitFor();
    await scope
      .locator(
        `.fcompare-card[data-project-id="${mmC.project_id}"] .fcompare-sample[data-preview-status="ready"]`,
      )
      .waitFor();
    const choose = async () => {
      await scope.getByLabel("Select fonts to compare").click();
      await scope.getByLabel("Filter projects").fill(importedId);
      await scope.locator(".fcompare-option").first().click();
      await scope.getByLabel("Filter projects").press("Escape");
    };
    await choose();
    if (reselect) {
      const card = scope.locator(
        `.fcompare-card[data-project-id="${importedId}"]`,
      );
      await card.locator('[data-preview-phase="compiling"]').waitFor();
      await card.locator(".fcompare-remove-btn").click();
      // Let the pending timer fire with the card absent.
      await delay(1500);
      await choose();
    }
    const importedSample = scope.locator(
      `.fcompare-card[data-project-id="${importedId}"] .fcompare-sample[data-preview-status="ready"]`,
    );
    await importedSample.waitFor({ timeout: 30000 });
    const family = await importedSample.evaluate((el) => el.style.fontFamily);
    assert.ok(
      family.includes("FontcelCmp_"),
      `Expected imported font to render with its own @font-face, got ${family}`,
    );
    for (const pid of [mmA.project_id, mmB.project_id, mmC.project_id]) {
      await scope
        .locator(
          `.fcompare-card[data-project-id="${pid}"] .fcompare-sample[data-preview-status="ready"]`,
        )
        .waitFor();
    }
    assert.equal(
      await scope.locator('[data-preview-status="loading"]').count(),
      0,
    );
  };

  const fcImported = await browser.newPage({
    viewport: { width: 1280, height: 800 },
  });
  fcImported.on("pageerror", (err) => errors.push(err.message));
  await fcImported.goto(`${base}/?project=${mmA.project_id}`);
  await fcImported.getByLabel("Active project").waitFor();
  await addImportedToCompare(fcImported);
  await fcImported.close();

  const fcEmbed = await browser.newPage({
    viewport: { width: 1100, height: 760 },
  });
  fcEmbed.on("pageerror", (err) => errors.push(err.message));
  let pendingOnce = true;
  await fcEmbed.exposeFunction("forwardFontcelTool", async (params) => {
    const res = await client.callTool(params);
    if (
      pendingOnce &&
      params.arguments?.preview_projects?.includes(importedId)
    ) {
      pendingOnce = false;
      Object.assign(res.structuredContent.previews[0], {
        pending: true,
        available: false,
        font_otf_base64: "",
      });
    }
    return res;
  });
  await fcEmbed.setContent("<!doctype html><body></body>");
  await fcEmbed.addScriptTag({ content: hostScript });
  await fcEmbed.evaluate(
    async ({ pid, doc }) => {
      await window.mountFontcel({ project: pid, html: doc });
    },
    { pid: mmA.project_id, doc: html },
  );
  const fcEmbedFrame = fcEmbed.frameLocator('iframe[title="Embedded Fontcel"]');
  await fcEmbedFrame.getByLabel("Active project").waitFor();
  await addImportedToCompare(fcEmbedFrame, true);
  await fcEmbed.close();

  // A real designer plus agent pass. Use a new project so the checks also
  // exercise revision-scoped proof state and leave the main fixture intact.
  const { project_id: refineId } = await tool("manage_project", {
    action: "create",
    name: "Spacing test",
  });
  await tool("run_glyph_script", {
    project_id: refineId,
    expected_revision: 0,
    label: "Draw controls",
    script: `
for ch in "HO":
    font.glyph(ch, advance=600).rect(50,0,100,700)
font.set_preview("HOHO")
`,
  });
  await tool("apply_edit", {
    project_id: refineId,
    expected_revision: 1,
    label: "Add master",
    operations: [
      { op: "create_master", id: "black", name: "Black", weight: 900 },
      { op: "kern_rule", left: "H", right: "O", source: "black", value: -120 },
      { op: "set_proof_features", features: { language: "de", liga: false } },
    ],
  });
  const refine = await browser.newPage({
    viewport: { width: 1280, height: 820 },
  });
  refine.on("pageerror", (err) => errors.push(err.message));
  await refine.goto(`${base}/?project=${refineId}`);
  const proof = refine.getByLabel("Proof text", { exact: true });
  const slider = refine.getByLabel("Weight", { exact: true });
  const options = refine.getByRole("button", { name: "Proof options" });
  await options.click();
  assert.equal(await refine.locator(".proof-line").getAttribute("lang"), "de");
  assert.equal(
    await refine
      .getByRole("button", { name: "liga", exact: true })
      .getAttribute("aria-pressed"),
    "false",
  );
  for (const [location, expectedWidth] of [
    [400, 240],
    [650, 228],
    [900, 216],
  ]) {
    await slider.fill(String(location));
    await refine.waitForFunction(
      (expected) =>
        Math.abs(
          document.querySelector(".proof-trial").getBoundingClientRect().width -
            expected,
        ) < 0.1,
      expectedWidth,
    );
    assert.equal(
      await refine.locator(".proof-kern-chip").isVisible(),
      location !== 650,
    );
  }
  await refine.getByRole("button", { name: "Compare spacing" }).click();
  const rows = refine.locator(".spacing-lines div > span:last-child");
  const widths = await rows.evaluateAll((els) =>
    els.map((e) => e.getBoundingClientRect().width),
  );
  assert.ok(widths[1] < widths[0]);
  const controls = refine.getByRole("button", { name: /Control strings/ });
  await controls.click();
  assert.match(await rows.first().textContent(), /HH.HH  OO.OO/);
  await controls.click();
  for (const sample of ["H".repeat(24) + "HO", "😀HOO"]) {
    await proof.fill(sample);
    await proof.press("End");
    await proof.press("ArrowLeft");
    if (sample.startsWith("😀")) await proof.press("ArrowLeft");
    await refine.locator(".proof-kern-chip").getByText("HO -120").waitFor();
  }
  await refine.getByTitle("Tighten pair -10u").click();
  await refine.locator(".proof-kern-chip").getByText("HO -130").waitFor();
  const pairs = async (wght) =>
    (
      await tool("read_font", {
        project_id: refineId,
        pairs: ["HO", "OO"],
        location: { wght },
      })
    ).pairs;
  assert.equal((await pairs(900)).HO.effective, -130);
  assert.equal((await pairs(900)).OO.effective, 0);
  assert.equal((await pairs(400)).HO.effective, 0);
  await options.click();
  await refine.getByText("Manual tools").click();
  await refine.getByRole("tab", { name: "QA" }).click();
  await refine.getByRole("button", { name: "Run QA" }).click();
  const results = refine.locator(".qa-results");
  await results.waitFor();
  await refine.getByLabel("QA export target").selectOption("ttf");
  assert.equal(await results.count(), 0);
  await refine.getByLabel("QA export target").selectOption("otf");
  await results.waitFor();
  await refine.getByText("Glyph review", { exact: true }).click();
  await refine.getByLabel("Review status").selectOption("review");
  await refine.getByLabel("Glyph note").fill("Check rhythm");
  await refine.getByRole("button", { name: "Save review" }).click();
  await refine.getByText("1 pending", { exact: true }).waitFor();
  assert.equal(await results.count(), 0);
  const pending = await tool("render_specimen", {
    project_id: refineId,
    mode: "review",
    review_status: "review",
  });
  assert.deepEqual(pending.glyphs, ["H"]);
  const reviewed = await tool("read_font", {
    project_id: refineId,
    glyph_id: "H",
  });
  assert.equal(reviewed.glyph.note, "Check rhythm");
  await refine.locator(".glyph-tile", { hasText: "O" }).first().click();
  await refine.getByRole("button", { name: "Next pending · H" }).click();
  assert.equal(
    await refine.getByLabel("Glyph note").inputValue(),
    "Check rhythm",
  );
  await refine.getByLabel("Import font file").setInputFiles(denseFile);
  const dialog = refine.getByRole("dialog");
  await dialog.getByText(/Only flat horizontal kerning/).waitFor();
  await dialog.getByRole("button", { name: "Continue editing" }).click();
  await dialog.waitFor({ state: "hidden" });
  await refine.close();
  assert.deepEqual(errors, []);
  console.log("Fontcel browser + sandboxed MCP App embed verification passed.");
} finally {
  await browser?.close();
  await client.close();
  server.kill();
  await stopped;
  await rm(home, { recursive: true, force: true });
}
