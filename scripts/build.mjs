import { mkdir, readdir } from "node:fs/promises";
import path from "node:path";
import { iconFile, wordmarkFile } from "../web/brand/identity.ts";

const MASTERS_PATH = path.resolve("web/brand/masters.json");
const WORD_LETTERS = new Set(["F", "o", "n", "t", "c", "e", "l"]);
const TYPE_CODE = { line: "l", off: "o", curve: "c" };

// The wordmark varies only in width and weight. Pack those masters for the
// seven letters, storing their shared point types once per glyph.
const compactBrandMasters = {
  name: "compact-brand-masters",
  setup({ onLoad }) {
    onLoad({ filter: /web[\\/]brand[\\/]masters\.json$/ }, async (args) => {
      if (path.resolve(args.path) !== MASTERS_PATH) return undefined;
      const raw = await Bun.file(args.path).json();
      const glyphs = {};
      for (const [letter, entry] of Object.entries(raw.glyphs)) {
        if (!WORD_LETTERS.has(letter)) continue;
        const first = Object.values(entry.masters)[0];
        const t = first.contours.map((contour) =>
          contour.map(([, , kind]) => TYPE_CODE[kind] ?? "l").join(""),
        );
        const m = {};
        for (const [mName, drawing] of Object.entries(entry.masters)) {
          if (mName.endsWith("Tall")) continue;
          const flat = drawing.contours.map((contour) => {
            const coords = [];
            for (const [x, y] of contour) coords.push(x, y);
            return coords;
          });
          m[mName] = [drawing.width, drawing.lsb, drawing.rsb, ...flat];
        }
        glyphs[letter] = { t, m };
      }
      return { contents: JSON.stringify({ glyphs }), loader: "json" };
    });
  },
};

// Emit `.woff` imports as an in-memory Uint8Array (used by web/panel/panel.tsx
// because sandboxed hosts may refuse data: font URLs) and `.png` and `.webp`
// imports as inline data URLs (Bun 1.4.5's built-in `dataurl` loader emits empty strings
// for `.png` when bundling in memory without `outdir`).
const inlineAssets = {
  name: "inline-assets",
  setup({ onLoad }) {
    onLoad({ filter: /\.woff$/ }, async (args) => {
      const b64 = Buffer.from(await Bun.file(args.path).arrayBuffer()).toString(
        "base64",
      );
      return {
        contents:
          `const s=atob(${JSON.stringify(b64)});` +
          "const u=new Uint8Array(s.length);" +
          "for(let i=0;i<s.length;i++)u[i]=s.charCodeAt(i);" +
          "export default u;",
        loader: "js",
      };
    });
    onLoad({ filter: /\.(png|webp)$/ }, async (args) => {
      const b64 = Buffer.from(await Bun.file(args.path).arrayBuffer()).toString(
        "base64",
      );
      return {
        contents: `export default ${JSON.stringify(`data:image/${path.extname(args.path).slice(1)};base64,${b64}`)};`,
        loader: "js",
      };
    });
  },
};

const assertSuccess = (label, res) => {
  if (!res.success) {
    const details = res.logs.map((l) => l.message || String(l)).join("\n");
    throw new Error(`Bun.build failed for ${label}:\n${details}`);
  }
  return res;
};

const minifyCss = async (filePath) => {
  const res = assertSuccess(
    filePath,
    await Bun.build({
      entrypoints: [filePath],
      minify: true,
    }),
  );
  return (await res.outputs[0].text()).trim();
};

const bundle = async (entry, plugins = []) => {
  const res = assertSuccess(
    entry,
    await Bun.build({
      entrypoints: [entry],
      plugins: [compactBrandMasters, inlineAssets, ...plugins],
      target: "browser",
      format: "esm",
      minify: true,
      metafile: true,
      define: { "process.env.NODE_ENV": '"production"' },
    }),
  );
  return { code: await res.outputs[0].text(), metafile: res.metafile };
};

// The logo files come directly from the TypeScript module the editor draws with.
const icon = iconFile();
await mkdir("docs/brand", { recursive: true });
for (const [name, svg] of [
  ["wordmark.svg", wordmarkFile(1000)],
  ["wordmark-white.svg", wordmarkFile(1000, "#ffffff")],
])
  await Bun.write("docs/brand/" + name, svg);
await Bun.write("fontcel/icon.svg", icon);

const font = Buffer.from(
  await Bun.file("web/brand/fonts/LibreFranklin.woff").arrayBuffer(),
).toString("base64");
const fontFace =
  '@font-face{font-family:"Libre Franklin";font-weight:100 900;src:url(data:font/woff;base64,' +
  font +
  ') format("woff")}';
const studioCss = await minifyCss("web/studio.css");
const editorCss = fontFace + studioCss;

/** One HTML file that needs nothing else, online or offline. */
const page = (title, css, bundled) =>
  '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>' +
  title +
  '</title><link rel="icon" href="data:image/svg+xml;base64,' +
  Buffer.from(icon).toString("base64") +
  '"><style>' +
  css +
  '</style></head><body><div id="root"></div><script type="module">' +
  bundled.code.replace(/<\/script/gi, "<\\/script") +
  "</script></body></html>";

const result = await bundle("web/studio.tsx");
await Bun.write(
  "fontcel/studio.html",
  page("Fontcel — Typeface editor", editorCss, result),
);
const panelBundle = await bundle("web/panel/panel.tsx");
const panelCss = await minifyCss("web/panel/panel.css");
// The panel loads its font from memory, because a host may refuse data URLs.
await Bun.write(
  "fontcel/panel.html",
  page("Fontcel", studioCss + panelCss, panelBundle),
);

// The website embeds the current Fontcel Studio as it ships, with a recorded
// transport instead of a server and a static wordmark so the demo logo stays
// calm during playback.
const replayed = await bundle("web/studio.tsx", [
  {
    name: "replay-studio",
    setup({ onResolve }) {
      onResolve({ filter: /^\.\/bridge$/ }, ({ importer }) =>
        importer.startsWith(path.resolve("web") + path.sep) &&
        !importer.endsWith(path.join("web", "site", "studio-bridge.ts"))
          ? { path: path.resolve("web/site/studio-bridge.ts") }
          : undefined,
      );
      onResolve({ filter: /^\.\/brand\/Wordmark$/ }, ({ importer }) =>
        importer.endsWith(path.join("web", "TopBar.tsx")) ||
        importer.endsWith(path.join("web", "studio.tsx"))
          ? { path: path.resolve("web/site/panel-wordmark.ts") }
          : undefined,
      );
    },
  },
]);
const studioReplayPage = page("Fontcel", editorCss, replayed);
const siteCss = await minifyCss("web/site/site.css");
const siteBundle = await bundle("web/site/site.tsx");
const site = page(
  "Fontcel: a typeface editor for your AI chat",
  editorCss + siteCss,
  siteBundle,
);
const packages = new Set();
for (const build of [result, panelBundle, replayed, siteBundle]) {
  for (const input of Object.keys(build.metafile.inputs)) {
    const pkg = input.match(/(?:^|\/)node_modules\/((?:@[^/]+\/)?[^/]+)/)?.[1];
    if (pkg) packages.add(pkg);
  }
}
const notices = [
  "Libre Franklin, including the modified outlines and fonts in the Franklin Sans demo — LICENSE.txt\n\n" +
    (await Bun.file("web/brand/fonts/LICENSE.txt").text()),
];
for (const pkg of [...packages].sort()) {
  const dir = "node_modules/" + pkg;
  const files = (await readdir(dir)).filter((f) =>
    /^(license|licence|notice)(\.|$)/i.test(f),
  );
  for (const file of files.sort())
    notices.push(
      pkg + " — " + file + "\n\n" + (await Bun.file(dir + "/" + file).text()),
    );
}
const thirdParty = notices.join("\n\n").replace(/[ \t]+$/gm, "");
await Bun.write("fontcel/THIRD_PARTY_NOTICES.txt", thirdParty);

// The standalone site must also carry notices when served without the source tree.
const licenses = (await Bun.file("LICENSE").text()) + "\n" + thirdParty;
await mkdir("site", { recursive: true });
await Bun.write(
  "site/index.html",
  site
    .replace(
      "</body>",
      () =>
        '<script type="text/plain" id="licenses">' +
        licenses.replace(/<\/script/gi, "<\\/script") +
        "</script></body>",
    )
    .replace(
      "</title>",
      () =>
        '</title><meta name="description" content="Fontcel is an MCP app for Claude Desktop and for Codex in the ChatGPT desktop app. Ask for letters in the chat, change them by hand, and export a font.">',
    )
    .replace(
      '<script type="module">',
      (start) =>
        '<script type="application/json" id="studio-page">' +
        JSON.stringify(studioReplayPage).replaceAll("<", "\\u003c") +
        "</script>" +
        start,
    ),
);
