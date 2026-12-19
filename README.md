<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/wordmark-white.svg">
    <img src="docs/brand/wordmark.svg" alt="Fontcel" width="320">
  </picture>
</h1>

<p align="center">
  <strong>A local typeface editor for you and your AI assistant.</strong>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#connect-an-assistant">MCP setup</a> ·
  <a href="docs/reference.md">Reference</a>
</p>

![Fontcel editing the outline of a lowercase g in Libre Franklin, with a live text proof and a shared edit history](docs/axis-workspace.png)

Draw letters in your browser or ask an assistant to sketch them from a brief or reference image. You share one canvas and one undo history.

Watch a line of text change as you refine curves and kerning. Compare revisions, check the font, and [export](docs/reference.md#import-and-export) OTF, TTF, WOFF2, variable fonts, or editable UFO sources.

## Quick start

Use [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.12–3.14. The browser editor works offline after setup. No frontend build or API key is required.

**Install [Fontcel 0.1.0b1](https://github.com/petermiller310/fontcel/releases/tag/v0.1.0b1)**

```sh
uv tool install --python 3.13 https://github.com/petermiller310/fontcel/releases/download/v0.1.0b1/fontcel-0.1.0b1-py3-none-any.whl
fontcel browser
```

<details>
<summary>Run from source instead</summary>

```sh
git clone https://github.com/petermiller310/fontcel.git
cd fontcel
uv run --locked --no-dev --python 3.13 fontcel browser
```

</details>

Open [127.0.0.1:9176](http://127.0.0.1:9176/). In the **Forma** starter project, enter `nano` in **Live proof** and press Enter. Select **o**, click **Edit**, and drag a point to see the word change.

Projects, history, and exports live in `~/.fontcel/`. Set `FONTCEL_HOME` to [change the location](docs/reference.md#host-setup).

## Connect an assistant

Fontcel runs a local [MCP](https://modelcontextprotocol.io/) server. Hosts that support [MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview) can open the editor in chat. Your assistant can receive tool results, including specimen images.

Choose your [host](docs/reference.md#host-setup) below. If running from source, prefix each `fontcel setup` command with `uv run --locked --no-dev` in the checkout.

<details>
<summary><strong>Claude Desktop</strong> · macOS or Windows</summary>

```sh
fontcel setup claude
```

Fully quit and reopen Claude Desktop.

</details>

<details>
<summary><strong>ChatGPT Desktop or Codex</strong> · local chats with the Codex CLI</summary>

```sh
fontcel setup chatgpt
```

Select **Fontcel** in a new local Work or Codex chat.

</details>

<details>
<summary><strong>Claude Code</strong></summary>

```sh
fontcel setup claude-code
```

Launch Claude with the `--plugin-dir` command printed by setup.

</details>

**Example prompt**

> Use Fontcel to start a geometric sans. Draw H, O, n, and o, then show me “OH no” before drawing the rest.

## Guides

- [Editor shortcuts and glyph review](docs/reference.md#editing-by-hand) · [Comparing revisions](docs/reference.md#comparing-revisions)
- [Typeface design workflow](fontcel/skills/design-typeface/SKILL.md) · [MCP tools](docs/reference.md#mcp-tools)
- [Contributing](CONTRIBUTING.md) · [Setup and tests](CONTRIBUTING.md#setup-and-checks) · [Performance measurements](docs/performance.md)

## License

Fontcel’s original code is available under the [MIT License](LICENSE). Libre Franklin and the modified fonts and glyph outlines in the website demo use the [SIL Open Font License 1.1](web/brand/fonts/LICENSE.txt). See the [third-party notices](fontcel/THIRD_PARTY_NOTICES.txt) for bundled libraries and font credits.
