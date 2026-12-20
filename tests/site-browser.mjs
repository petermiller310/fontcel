import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright";

// The website, opened as a file, so nothing can answer it but itself.
const address = pathToFileURL("site/index.html").href;
// SITE_BROWSER runs it in another browser of the same family, such as Brave.
const browser = await chromium.launch({
  executablePath: process.env.SITE_BROWSER,
});
const problems = [];

async function open(width, height, options = {}) {
  const page = await browser.newPage({
    viewport: { width, height },
    ...options,
  });
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(message.text());
  });
  page.on("request", (request) => {
    if (/^(https?|wss?):/.test(request.url())) problems.push(request.url());
  });
  await page.goto(address);
  await page.locator("h1").waitFor();
  return page;
}

// What each app's session looks like and ends with.
const APPS = [
  {
    id: "claude",
    name: "Claude",
    place: "Claude Desktop",
    steps: ["Drew F", "Drew o", "Drew l", "Kerned the word"],
    exported: "Exported Fontcel-Walk-Bold-r14.otf",
    last: "l",
    // The last save is kerning, so there is no letter to follow.
    still: "F",
    proof: "Fontcel",
    coverage: "7 of 95 drawn",
    pick: "e",
  },
  {
    id: "codex",
    name: "Codex",
    place: "Codex in ChatGPT Desktop",
    steps: ["Redrew R", "Redrew g", "Redrew the capitals"],
    exported: "Exported Franklin-Sans-Black-r9.otf",
    last: "0",
    still: "0",
    proof: "The Quick Brown Fox Jumps Over The Lazy Dog",
    coverage: "62 of 95 drawn",
    pick: "O",
  },
];

function replay(page, { id, name }) {
  const demo = page.getByRole("region", { name: "Demo", exact: true });
  const bay = demo.locator(`.bay-${id}`);
  const studio = bay.frameLocator("iframe");
  return {
    demo,
    bay,
    studio,
    control: demo.locator(".demo-play"),
    steps: bay.locator(".chat-step"),
    pane: bay.locator(".app-pane"),
    glyphTitle: studio.locator(".stage-identity strong"),
    canvas: studio.locator(".glyph-canvas"),
    choose: async () => {
      const button = demo.getByRole("button", { name, exact: true });
      await button.click();
      assert.equal(await button.getAttribute("aria-pressed"), "true");
    },
  };
}

const exactly = (text) =>
  new RegExp(`^${text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`);
const boxOf = (locator) => locator.boundingBox();

async function fits(page, name) {
  const [content, room] = await page.evaluate(() => [
    document.documentElement.scrollWidth,
    innerWidth,
  ]);
  assert.ok(content <= room, `${name}: ${content} wide in ${room}`);
}

/** One session from the request to the exported font, and then the live Studio. */
async function playsThrough(app) {
  const { name } = app;
  const page = await open(1440, 900);
  const {
    demo,
    bay,
    studio,
    control,
    steps,
    pane,
    glyphTitle,
    canvas,
    choose,
  } = replay(page, app);
  await demo.scrollIntoViewIfNeeded();
  await demo.locator(".wall").hover();
  await control.getByText("Pause").waitFor();
  await choose();
  assert.equal(await bay.locator(".app-place").innerText(), app.place);

  await steps.filter({ hasText: exactly("Opened Fontcel") }).waitFor();
  await canvas.waitFor({ timeout: 5000 });
  assert.ok((await boxOf(bay)).width > 1150, `${name}: holds the wall`);
  for (const text of app.steps)
    await steps.filter({ hasText: exactly(text) }).waitFor({ timeout: 8000 });
  assert.ok((await boxOf(pane)).width > 780, `${name}: the Studio has room`);

  await control.click();
  await control.getByText("Play").waitFor();
  const held = await steps.count();
  await page.waitForTimeout(1200);
  assert.equal(await steps.count(), held, "Nothing happens while paused");
  await control.click();

  // It was picked by hand, so it ends instead of giving the other app a turn.
  await steps.filter({ hasText: exactly(app.exported) }).waitFor();
  await control.getByText("Play again").waitFor({ timeout: 12000 });
  await glyphTitle
    .filter({ hasText: exactly(app.last) })
    .waitFor({ timeout: 3000 });
  assert.equal(await studio.locator(".proof-input").inputValue(), app.proof);
  await studio.getByLabel("Toggle inspector").click();
  // The list keeps to the latest six.
  assert.equal(await studio.locator(".activity-list li").count(), 6);

  // The Studio is live: letters, grid, nodes and characters.
  await studio
    .locator(".glyph-tile")
    .filter({ hasText: new RegExp(`^${app.pick}`) })
    .first()
    .click();
  await glyphTitle.filter({ hasText: exactly(app.pick) }).waitFor();
  assert.equal(await studio.getByLabel("Follow").isChecked(), false);
  await studio.getByRole("button", { name: "Grid", exact: true }).click();
  await studio.locator(".canvas-grid-badge").waitFor();
  await studio.getByRole("button", { name: "Nodes", exact: true }).click();
  assert.equal(await studio.locator(".node-dot").count(), 0);
  await studio.getByRole("button", { name: "Characters", exact: true }).click();
  await studio.getByText(app.coverage).waitFor({ timeout: 2000 });

  // Each of the three parts can be played from its start.
  await demo.getByRole("button", { name: /^Watch and refine/ }).click();
  await control.getByText("Pause").waitFor();
  await steps.filter({ hasText: exactly(app.steps[0]) }).waitFor();
  assert.ok((await steps.count()) < 5, `${name}: starts over`);
  await page.close();
}

/** Without a choice the apps take turns, and share one width while they do. */
async function takesTurns() {
  const page = await open(1440, 900);
  const [claude, codex] = APPS.map((app) => replay(page, app));
  await claude.demo.scrollIntoViewIfNeeded();
  await page.mouse.move(0, 0);
  const wall = await boxOf(claude.demo.locator(".wall"));
  const before = (await boxOf(codex.bay)).width;
  assert.ok(
    before > 60 && before < 130,
    `Codex is down to its name: ${before}`,
  );
  await codex.steps.first().waitFor({ timeout: 25000 });
  await page.waitForTimeout(600);
  const [a, b] = [await boxOf(claude.bay), await boxOf(codex.bay)];
  assert.ok(Math.abs(a.width - before) < 2, "Claude gave its space away");
  assert.ok(Math.abs(b.x + b.width - (wall.x + wall.width)) < 2);

  // The name of the other app is a way back to it.
  await claude.bay.locator(".bay-name").click();
  await claude.steps.first().waitFor({ timeout: 5000 });
  await page.close();
}

/** A short sum of the picture, so that a failure does not print all of it. */
const pixels = (canvas) =>
  canvas.evaluate((el) => {
    let sum = 0;
    for (const c of el.toDataURL()) sum = (sum * 31 + c.charCodeAt(0)) | 0;
    return sum;
  });

/** The share of the opening film that is ink: little until the word is filled. */
const inkOf = (canvas) =>
  canvas.evaluate((el) => {
    const { data } = el
      .getContext("2d")
      .getImageData(0, 0, el.width, el.height);
    let dark = 0;
    for (let i = 0; i < data.length; i += 4) dark += data[i + 1] < 128 ? 1 : 0;
    return dark / (data.length / 4);
  });

/** The two films run, stop, and answer a click. */
async function walks() {
  const page = await open(1440, 900);
  const film = page.locator(".reel-film canvas");
  const first = await pixels(film);
  await page.waitForTimeout(400);
  assert.notEqual(await pixels(film), first, "the letters walk in");
  const outlined = await inkOf(film);
  await page.waitForTimeout(5600);
  const filled = await inkOf(film);
  assert.ok(
    filled > 0.16 && filled > outlined * 2,
    `the word is finished after six seconds: ${outlined} to ${filled}`,
  );
  await page.getByRole("button", { name: "Pause the letters" }).click();
  const held = await pixels(film);
  await page.waitForTimeout(300);
  assert.equal(await pixels(film), held, "the film can be paused");
  await page.locator(".reel-film").click();
  await page.waitForTimeout(250);
  assert.notEqual(await pixels(film), held, "a click makes the letters jump");
  await page.waitForTimeout(1800);
  assert.equal(await pixels(film), held, "and they land where they were");
  await page.getByRole("button", { name: "Play the letters" }).click();

  const march = page.locator(".reel-march canvas");
  await march.scrollIntoViewIfNeeded();
  const step = await pixels(march);
  await page.waitForTimeout(300);
  assert.notEqual(await pixels(march), step, "the word marches");
  await page.close();
}

/** Two revisions of a word, with an edge that follows the pointer and the keys. */
async function compares() {
  const page = await open(1440, 900);
  const overlay = page.locator(".overlay");
  await overlay.scrollIntoViewIfNeeded();
  const edge = () =>
    overlay.evaluate((el) =>
      parseFloat(el.style.getPropertyValue("--edge-at")),
    );
  const start = await edge();
  await page.waitForTimeout(400);
  assert.notEqual(await edge(), start, "the edge moves by itself");
  const box = await boxOf(overlay);
  await page.mouse.move(box.x + box.width * 0.25, box.y + box.height / 2);
  await page.waitForTimeout(100);
  assert.ok(Math.abs((await edge()) - 25) < 1, "the edge follows the pointer");
  await page.mouse.move(0, 0);
  await overlay.getByRole("slider").focus();
  await page.keyboard.press("Home");
  assert.equal(await edge(), 0);
  await page.keyboard.press("End");
  assert.equal(await edge(), 100);
  await page.close();
}

/** What the page says Fontcel is, and how to get it. */
async function explains() {
  const page = await open(1440, 900, {
    permissions: ["clipboard-read", "clipboard-write"],
  });
  const about = await page.locator(".intro").innerText();
  assert.match(about, /typeface editor/);
  assert.match(about, /MCP app/);

  // The title is two lines, and the longer one is as wide as its column.
  const title = await page.locator("h1").evaluate((el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const { width, height } = range.getBoundingClientRect();
    const size = parseFloat(getComputedStyle(el).fontSize);
    return { share: width / el.clientWidth, lines: height / size };
  });
  assert.ok(title.share > 0.97 && title.share <= 1, `title: ${title.share}`);
  assert.ok(title.lines > 1.8 && title.lines < 2.5, `lines: ${title.lines}`);

  // Under the film, the editor with a whole font in it, which leads to the demo.
  const glimpse = page.getByRole("link", { name: /^The Fontcel editor with/ });
  await glimpse.locator("img").evaluate((img) => img.decode());
  await glimpse.focus();
  await page.keyboard.press("Enter");
  const replayed = page.getByRole("region", { name: "Demo", exact: true });
  await replayed.getByText("A scripted replay, not a live chat.").waitFor();
  await replayed.locator(".demo-play").getByText("Pause").waitFor();
  // It scrolls there smoothly, and has to arrive before the page can go back.
  await page.waitForFunction(() => {
    const { top } = document.querySelector("#demo").getBoundingClientRect();
    return Math.abs(top - 24) < 1;
  });
  await page.evaluate(() => scrollTo({ top: 0, behavior: "instant" }));

  // The header: links, the interactive wordmark, and the way to the code.
  const header = page.locator("header.top");
  const logo = header.locator(".wordmark");
  const logoBox = await boxOf(logo);
  assert.ok(Math.abs(logoBox.x + logoBox.width / 2 - 720) < 2, "centered");
  const link = header.getByRole("link", { name: "GitHub" });
  assert.equal(
    await link.getAttribute("href"),
    "https://github.com/petermiller310/fontcel",
  );
  assert.equal(await link.getAttribute("rel"), "noopener noreferrer");
  for (const target of await header.locator("nav a").all()) {
    const id = await target.getAttribute("href");
    assert.equal(await page.locator(id).count(), 1, `${id} is on the page`);
  }
  const hairlines = () =>
    logo
      .locator("path")
      .evaluateAll((els) =>
        els.map((el) => el.classList.contains("hairline-letter")),
      );
  const resting = await hairlines();
  await page.mouse.move(
    logoBox.x + logoBox.width * 0.72,
    logoBox.y + logoBox.height / 2,
  );
  await page.waitForTimeout(420);
  assert.notDeepEqual(await hairlines(), resting, "the wordmark reacts");
  await page.mouse.move(0, 0);
  await page.waitForTimeout(420);
  assert.deepEqual(await hairlines(), resting, "and comes to rest");

  await page.getByRole("heading", { name: "From prompt to font" }).waitFor();
  assert.equal(await page.locator(".chapters li").count(), 3);
  await page.getByRole("heading", { name: "Edit by hand, too" }).waitFor();
  const picture = page.getByRole("img", { name: /^The Fontcel editor, / });
  assert.ok(await picture.evaluate((img) => img.decode().then(() => true)));

  // Every command can be copied as it is written.
  const commands = await page.locator(".install code").allInnerTexts();
  assert.equal(commands.length, 4);
  assert.match(commands[0], /^uv tool install --python 3\.13 https:\S+\.whl$/);
  assert.deepEqual(commands.slice(1), [
    "fontcel setup claude",
    "fontcel setup chatgpt",
    "fontcel browser",
  ]);
  const copy = page.getByRole("button", { name: /^Copy the command/ });
  for (const [i, command] of commands.entries()) {
    await copy.nth(i).click();
    await page.waitForTimeout(50);
    assert.equal(
      await page.evaluate(() => navigator.clipboard.readText()),
      command,
    );
  }

  const licenses = await page.locator("#licenses").textContent();
  assert.match(licenses, /SIL OPEN FONT LICENSE Version 1.1/);
  assert.match(licenses, /react-dom — LICENSE/);
  assert.match(licenses, /MIT License/);
  await page.close();
}

try {
  await explains();
  await Promise.all([walks(), compares()]);
  await Promise.all([...APPS.map(playsThrough), takesTurns()]);

  for (const [width, height] of [
    [1920, 1080],
    [1440, 900],
    [1440, 788],
    [1280, 720],
    [1024, 768],
    [768, 1024],
    [390, 844],
    [320, 640],
  ]) {
    const size = `${width} by ${height}`;
    const page = await open(width, height, { reducedMotion: "reduce" });
    assert.equal(await page.evaluate(() => window.scrollY), 0, size);
    const film = await boxOf(page.locator(".intro-film"));
    const glimpse = await boxOf(page.locator(".glimpse"));
    assert.ok(film.width > glimpse.width * 2 || width < 761, `${size}: film`);
    assert.ok(
      glimpse.y >= film.y + film.height && glimpse.y + glimpse.height <= height,
      `${size}: the glimpse is on the first screen`,
    );
    if (width > 760) {
      const install = await boxOf(page.locator(".button-first"));
      assert.ok(
        install.y + install.height <= height,
        `${size}: so is the way to install it`,
      );
    }
    const still = await pixels(page.locator(".reel-film canvas"));
    await page.waitForTimeout(250);
    assert.equal(await pixels(page.locator(".reel-film canvas")), still, size);
    for (const app of APPS) {
      const name = `${app.name}, ${size}`;
      const { control, bay, pane, glyphTitle, canvas, choose } = replay(
        page,
        app,
      );
      await choose();
      // With less motion asked for, the end of the session is there at once.
      await canvas.waitFor({ timeout: 5000 });
      await control.getByText("Play again").waitFor();
      await glyphTitle
        .filter({ hasText: exactly(app.still) })
        .waitFor({ timeout: 3000 });
      const outer = await boxOf(bay);
      const inner = await boxOf(pane);
      assert.ok(
        inner.x + inner.width <= outer.x + outer.width + 1 &&
          inner.y + inner.height <= outer.y + outer.height + 1,
        `${name}: the studio stays inside its window`,
      );
    }
    const header = page.locator("header.top");
    const logo = await boxOf(header.locator(".wordmark"));
    const nav = await boxOf(header.locator("nav"));
    const repo = await boxOf(header.locator(".top-repo"));
    assert.ok(
      nav.x + nav.width + 8 <= logo.x &&
        logo.x + logo.width + 8 <= repo.x &&
        repo.x + repo.width <= width,
      `${size}: the header fits without overlap`,
    );
    await fits(page, size);
    await page.close();
  }

  assert.deepEqual(problems, []);
  console.log("Fontcel website verification passed.");
} finally {
  await browser.close();
}
