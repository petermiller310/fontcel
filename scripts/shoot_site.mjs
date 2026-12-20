// Takes the website's picture of the editor, from a Fontcel that serves the
// projects made by scripts/record_site.py:
//
//   FONTCEL_HOME=/tmp/fontcel-site fontcel browser --port 9307
//   bun scripts/shoot_site.mjs http://127.0.0.1:9307/
//
// It is cut so that it can be read at the size it has on the page. Needs cwebp,
// for lossless pictures a third the size of PNG.
import { mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { chromium } from "playwright";

const address = process.argv[2];
if (!address) throw new Error("Give the address of the running Fontcel.");
const folder = await mkdtemp(path.join(tmpdir(), "fontcel-site-"));
const browser = await chromium.launch();

async function shoot(page, name, clip) {
  await page.mouse.move(1, 1);
  await page.evaluate(() => document.activeElement?.blur());
  await page.waitForTimeout(400);
  const png = path.join(folder, `${name}.png`);
  await page.screenshot({ path: png, clip });
  const webp = `web/site/screens/${name}.webp`;
  await Bun.$`cwebp -quiet -lossless -z 9 ${png} -o ${webp}`;
  console.log(webp, clip.width, clip.height, Bun.file(webp).size);
}

// A whole font in the editor, with one letter up close. The live proof is
// closed, which leaves more room for both. The inspector is open only to be cut
// off, because the stage is narrower beside it and the letter closer to the
// others.
async function editor(width, height) {
  const page = await browser.newPage({
    viewport: { width, height },
    deviceScaleFactor: 2,
  });
  await page.goto(address);
  await page
    .getByLabel("Active project")
    .selectOption({ label: "Franklin Sans" });
  await page.locator(".glyph-canvas").waitFor();
  await page.waitForTimeout(900);
  for (const [panel, open] of [
    ["inspector", "true"],
    ["live proof", "false"],
  ]) {
    const toggle = page.getByLabel(`Toggle ${panel}`);
    if ((await toggle.getAttribute("aria-expanded")) !== open)
      await toggle.click();
  }
  const tile = (char) =>
    page
      .locator(".glyph-tile")
      .filter({ hasText: new RegExp(`^${char}`) })
      .first();
  await tile("a").click();
  await page.waitForTimeout(500);
  for (let i = 0; i < 3; i += 1) await page.getByLabel("Zoom in").click();
  // Whole rows, from the last capitals on.
  await tile("U").evaluate((el) => {
    const grid = el.closest(".glyph-grid");
    grid.scrollTop +=
      el.getBoundingClientRect().top - grid.getBoundingClientRect().top;
  });
  return page;
}

// Nothing is typed or changed here: that would be a new save of the project.
for (const [name, width, height, top] of [
  ["editor", 1268, 480, 0],
  // For a phone, a smaller window without its top bar, so that more of it fits.
  ["editor-narrow", 1000, 557, 54],
]) {
  const page = await editor(width, height);
  const stage = await page.locator(".stage").boundingBox();
  await shoot(page, name, {
    x: 0,
    y: top,
    width: Math.floor(stage.x + stage.width),
    height: height - top,
  });
}
await browser.close();
