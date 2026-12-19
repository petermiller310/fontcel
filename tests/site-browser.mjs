import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright";

// The website, opened as a file, so nothing can answer it but itself.
const address = pathToFileURL("site/index.html").href;
const browser = await chromium.launch();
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
  return page;
}

// What each app's session looks like and ends with.
const FRANKLIN_SESSION = {
  startsOpen: true,
  panelsHidden: true,
  sequence: [
    ["Balanced R proportions and leg", "R"],
    ["Opened a counter and bowl", "a"],
    ["Rebalanced g lower loop", "g"],
    ["Smoothed S spine and terminals", "S"],
  ],
  last: "g",
  saves: 6,
  proofText: "The Quick Brown Fox Jumps Over The Lazy Dog",
  coverageText: "67 of 95 drawn",
  resetStep: "Balanced R proportions and leg",
  resetGlyph: "R",
};

const APPS = [
  {
    name: "Claude",
    about: "Claude Desktop",
    hostClass: "app-claude",
    placeholder: "Reply",
    sidebarTitle: null,
    ...FRANKLIN_SESSION,
  },
  {
    name: "Codex",
    about: "local Codex chat",
    hostClass: "app-chatgpt",
    placeholder: "Do anything",
    sidebarTitle: "Codex",
    ...FRANKLIN_SESSION,
  },
];

function replay(page) {
  const demo = page.getByRole("region", { name: "Demo", exact: true });
  const studio = demo.frameLocator("iframe");
  return {
    demo,
    studio,
    control: demo.locator(".replay-play"),
    steps: demo.locator(".chat-step"),
    frame: demo.locator(".app"),
    beside: demo.locator(".beside"),
    glyphTitle: studio.locator(".stage-identity strong"),
    canvas: studio.locator(".glyph-canvas"),
    async choose({ name, about }) {
      const button = demo.getByRole("button", { name, exact: true });
      await button.click();
      assert.equal(await button.getAttribute("aria-pressed"), "true");
      await demo.locator(".replay-bar").getByText(about).waitFor();
    },
  };
}

const widthOf = async (locator) => (await locator.boundingBox()).width;

async function fits(page, name) {
  const [content, room] = await page.evaluate(() => [
    document.documentElement.scrollWidth,
    innerWidth,
  ]);
  assert.ok(content <= room, `${name}: ${content} wide in ${room}`);
}

async function playsThrough(app) {
  const {
    name,
    hostClass,
    placeholder,
    sidebarTitle,
    startsOpen,
    panelsHidden,
    sequence,
    last,
    saves,
    proofText,
    coverageText,
    resetStep,
    resetGlyph,
  } = app;
  const page = await open(1440, 900);
  const {
    demo,
    studio,
    control,
    steps,
    frame,
    beside,
    glyphTitle,
    canvas,
    choose,
  } = replay(page);
  await control.getByText("Pause").waitFor();
  const { y, height } = await frame.boundingBox();
  assert.ok(y + height <= 900, "The whole window is on the first screen");
  await choose(app);

  // Verify the expected host window chrome (Claude Desktop vs ChatGPT Codex).
  assert.ok(
    await frame.evaluate((el, cls) => el.classList.contains(cls), hostClass),
    `${name}: uses ${hostClass} host chrome`,
  );
  assert.equal(
    await demo.locator(".chat-box p").innerText(),
    placeholder,
    `${name}: preserves host composer placeholder`,
  );
  if (sidebarTitle) {
    assert.equal(
      await demo.locator(".app-side strong").innerText(),
      sidebarTitle,
      `${name}: shows ${sidebarTitle} sidebar label`,
    );
  } else {
    assert.equal(await demo.locator(".app-side strong").count(), 0);
  }

  if (startsOpen) {
    assert.ok(
      (await widthOf(beside)) > 600,
      `${name}: starts already open beside the chat`,
    );
  } else {
    assert.ok((await widthOf(beside)) < 3, `${name}: the studio starts closed`);
  }
  await steps.getByText("Opened Fontcel", { exact: true }).waitFor();
  await canvas.waitFor({ timeout: 5000 });
  await studio.locator(".topbar .brand .wordmark").waitFor({ timeout: 5000 });

  const proofToggle = studio.getByLabel("Toggle live proof");
  const inspectorToggle = studio.getByLabel("Toggle inspector");
  if (panelsHidden) {
    assert.equal(await proofToggle.getAttribute("aria-expanded"), "false");
    assert.equal(await inspectorToggle.getAttribute("aria-expanded"), "false");
    assert.equal(await studio.locator(".proof-bar").isVisible(), false);
    assert.equal(await studio.locator(".inspector").isVisible(), false);
  } else {
    assert.equal(await proofToggle.getAttribute("aria-expanded"), "true");
    assert.equal(await inspectorToggle.getAttribute("aria-expanded"), "true");
  }

  const logoPaths = () =>
    studio
      .locator(".topbar .brand .wordmark path")
      .evaluateAll((els) =>
        els.map((el) => [el.getAttribute("d"), el.getAttribute("class")]),
      );
  const restingLogo = await logoPaths();
  assert.equal(
    restingLogo.length,
    7,
    `${name}: demo studio logo has 7 letters`,
  );
  await studio.locator(".topbar .brand").evaluate((brand) => {
    brand.dataset.logoMutations = "0";
    const observer = new MutationObserver((records) => {
      for (const record of records) {
        if (record.target instanceof SVGPathElement) {
          brand.dataset.logoMutations = String(
            Number(brand.dataset.logoMutations) + 1,
          );
        }
      }
    });
    observer.observe(brand, {
      subtree: true,
      attributes: true,
      attributeFilter: ["d", "class"],
    });
  });

  for (const [stepText, char] of sequence) {
    await steps.getByText(stepText, { exact: true }).waitFor();
    await glyphTitle
      .filter({ hasText: new RegExp(`^${char}$`) })
      .waitFor({ timeout: 3000 });
  }
  assert.ok((await widthOf(beside)) > 600, `${name}: the studio has half`);

  await control.click();
  await control.getByText("Play").waitFor();
  const held = await steps.count();
  await page.waitForTimeout(2500);
  assert.equal(await steps.count(), held, "Nothing happens while paused");
  await control.click();

  await control.getByText("Play again").waitFor({ timeout: 25000 });
  await glyphTitle
    .filter({ hasText: new RegExp(`^${last}$`) })
    .waitFor({ timeout: 3000 });

  // Verify Activity and Live proof can be toggled on when hidden by default.
  if (panelsHidden) {
    assert.equal(await studio.locator(".proof-bar").isVisible(), false);
    assert.equal(await studio.locator(".inspector").isVisible(), false);
    await proofToggle.click();
    await inspectorToggle.click();
  }
  assert.equal(await studio.locator(".activity-list li").count(), saves);
  assert.equal(await studio.locator(".proof-input").inputValue(), proofText);

  await studio.locator(".topbar .brand .wordmark").hover();
  await page.waitForTimeout(300);
  assert.deepEqual(
    await logoPaths(),
    restingLogo,
    `${name}: demo studio logo stays static`,
  );
  assert.equal(
    await studio
      .locator(".topbar .brand")
      .evaluate((brand) => Number(brand.dataset.logoMutations)),
    0,
    `${name}: demo studio logo never animates during playback`,
  );

  // Interactive studio controls: glyph picking, Grid/Nodes, Characters view.
  await studio.locator(".glyph-tile").filter({ hasText: /^O/ }).first().click();
  await glyphTitle.filter({ hasText: /^O$/ }).waitFor({ timeout: 2000 });
  assert.equal(await studio.getByLabel("Follow").isChecked(), false);

  await studio.getByRole("button", { name: "Grid", exact: true }).click();
  await studio.locator(".canvas-grid-badge").waitFor({ timeout: 2000 });
  await studio.getByRole("button", { name: "Nodes", exact: true }).click();
  assert.equal(await studio.locator(".node-dot").count(), 0);
  await studio.getByRole("button", { name: "Nodes", exact: true }).click();

  await studio.getByRole("button", { name: "Characters", exact: true }).click();
  await studio.locator(".coverage-view").waitFor({ timeout: 2000 });
  await studio.getByText(coverageText).waitFor({ timeout: 2000 });
  await studio.getByRole("button", { name: "Editor", exact: true }).click();
  await canvas.waitFor({ timeout: 2000 });

  // Play again resets replay, re-enables Follow, and restores default panel visibility.
  await control.click();
  await steps.getByText(resetStep, { exact: true }).waitFor();
  await glyphTitle
    .filter({ hasText: new RegExp(`^${resetGlyph}$`) })
    .waitFor({ timeout: 3000 });
  if (panelsHidden) {
    assert.equal(await proofToggle.getAttribute("aria-expanded"), "false");
    assert.equal(await inspectorToggle.getAttribute("aria-expanded"), "false");
  } else {
    assert.equal(await studio.getByLabel("Follow").isChecked(), true);
  }
  await page.close();
}

/** What the page says Fontcel is, interactive header, and removed sections stay gone. */
async function explains() {
  const page = await open(1440, 900);
  const about = await page.locator(".intro").innerText();
  assert.match(about, /typeface editor/);
  assert.match(about, /MCP app/);

  // Header: larger interactive hover wordmark + black icon-only GitHub mark.
  const header = page.locator("header.top");
  assert.equal((await header.innerText()).trim(), "");
  const headerLogo = header.locator(".wordmark");
  const logoBox = await headerLogo.boundingBox();
  assert.ok(logoBox.height >= 48, `header wordmark height ${logoBox.height}`);
  assert.ok(logoBox.width >= 140, `header wordmark width ${logoBox.width}`);
  assert.equal(await headerLogo.getAttribute("aria-label"), "Fontcel");

  const headerLogoState = () =>
    headerLogo
      .locator("path")
      .evaluateAll((els) =>
        els.map((el) => [
          el.getAttribute("d"),
          el.classList.contains("hairline-letter"),
        ]),
      );
  const restingHeaderLogo = await headerLogoState();
  assert.equal(restingHeaderLogo.length, 7);
  await page.mouse.move(
    logoBox.x + logoBox.width * 0.72,
    logoBox.y + logoBox.height / 2,
  );
  await page.waitForTimeout(420);
  const hoveredHeaderLogo = await headerLogoState();
  assert.notDeepEqual(
    hoveredHeaderLogo,
    restingHeaderLogo,
    "header wordmark reshapes letters on hover",
  );
  assert.notDeepEqual(
    hoveredHeaderLogo.map(([, hairline]) => hairline),
    restingHeaderLogo.map(([, hairline]) => hairline),
    "header wordmark shifts the hairline letter on hover",
  );
  await page.mouse.move(0, 0);
  await page.waitForTimeout(420);
  const returnedHeaderLogo = await headerLogoState();
  assert.deepEqual(
    returnedHeaderLogo.map(([, hairline]) => hairline),
    restingHeaderLogo.map(([, hairline]) => hairline),
    "header wordmark returns to resting hairline after pointer leaves",
  );

  const licenses = await page.locator("#licenses").textContent();
  assert.match(licenses, /SIL OPEN FONT LICENSE Version 1.1/);
  assert.match(licenses, /react-dom — LICENSE/);
  assert.match(licenses, /MIT License/);

  const repo = header.locator(".top-repo");
  const mark = repo.locator(".github-mark");
  await mark.waitFor();
  const markBox = await mark.boundingBox();
  assert.ok(markBox.width >= 28, `GitHub mark width ${markBox.width}`);
  assert.ok(markBox.height >= 28, `GitHub mark height ${markBox.height}`);
  assert.equal(
    await repo.evaluate((el) => getComputedStyle(el).color),
    "rgb(0, 0, 0)",
    "GitHub mark is black",
  );
  const link = header.getByRole("link", { name: "Fontcel on GitHub" });
  assert.equal(await link.count(), 1);
  assert.equal(
    await link.getAttribute("href"),
    "https://github.com/petermiller310/fontcel",
  );
  assert.equal(await link.getAttribute("target"), "_blank");
  assert.equal(await link.getAttribute("rel"), "noopener noreferrer");
  assert.equal(await page.locator('a[href*="github"]').count(), 1);

  // Kept sections remain intact.
  await page.getByRole("heading", { name: "From prompt to font" }).waitFor();
  assert.equal(await page.locator(".steps li").count(), 3);
  await page.getByRole("heading", { name: "Edit by hand, too" }).waitFor();
  const picture = page.getByRole("img", { name: /^The Fontcel editor/ });
  assert.ok(await picture.evaluate((img) => img.decode().then(() => true)));

  // Removed sections and statements stay gone.
  assert.equal(await page.locator(".places, .hosts, .facts").count(), 0);
  assert.equal(await page.locator("footer").count(), 0);
  const bodyText = await page.locator("body").innerText();
  assert.doesNotMatch(bodyText, /In development/i);
  assert.doesNotMatch(bodyText, /Where it works/i);
  assert.doesNotMatch(bodyText, /Ordinary ChatGPT/i);
  assert.doesNotMatch(bodyText, /Local stdio/i);
  assert.doesNotMatch(bodyText, /Host’s model/i);
  assert.doesNotMatch(bodyText, /Offline browser/i);
  assert.doesNotMatch(bodyText, /The assistant sees only/i);
  assert.doesNotMatch(bodyText, /Independent project/i);
  await page.close();
}

try {
  await explains();
  await Promise.all(APPS.map(playsThrough));

  for (const [width, height] of [
    [1920, 1080],
    [1440, 900],
    [1024, 768],
    [768, 1024],
    [390, 844],
    [320, 640],
  ]) {
    const page = await open(width, height, { reducedMotion: "reduce" });
    for (const app of APPS) {
      const name = `${app.name}, ${width} by ${height}`;
      const { control, studio, frame, beside, glyphTitle, canvas, choose } =
        replay(page);
      await choose(app);
      // With less motion asked for, the end of the session is there at once.
      await canvas.waitFor({ timeout: 4000 });
      await control.getByText("Play again").waitFor();
      await glyphTitle
        .filter({ hasText: new RegExp(`^${app.last}$`) })
        .waitFor({ timeout: 3000 });
      if (app.panelsHidden) {
        assert.equal(
          await studio.locator(".proof-bar").isVisible(),
          false,
          name,
        );
        assert.equal(
          await studio.locator(".inspector").isVisible(),
          false,
          name,
        );
      }
      const outer = await frame.boundingBox();
      const inner = await beside.boundingBox();
      assert.ok(
        inner.x + inner.width <= outer.x + outer.width + 1 &&
          inner.y + inner.height <= outer.y + outer.height + 1,
        `${name}: the studio stays inside its window`,
      );
    }
    assert.equal(
      await page.evaluate(() => window.scrollY),
      0,
      `${width} by ${height}: page stays scrolled at top on load`,
    );
    const headerLogoBox = await page
      .locator("header.top .wordmark")
      .boundingBox();
    const headerRepoBox = await page
      .locator("header.top .top-repo")
      .boundingBox();
    assert.ok(
      headerLogoBox.x + headerLogoBox.width + 8 <= headerRepoBox.x &&
        headerRepoBox.x + headerRepoBox.width <= width,
      `${width} by ${height}: header logo and GitHub mark fit without overlap`,
    );
    await fits(page, `${width} by ${height}`);
    await page.close();
  }

  assert.deepEqual(problems, []);
  console.log("Fontcel website verification passed.");
} finally {
  await browser.close();
}
