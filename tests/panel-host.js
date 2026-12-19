// A simulation of ChatGPT's thread entrypoint and of Claude's side panel, written from their published docs. It is neither.
import {
  AppBridge,
  getToolUiResourceUri,
  PostMessageTransport,
  RESOURCE_MIME_TYPE,
} from "@modelcontextprotocol/ext-apps/app-bridge";

const panels = new Map();

/** Everything a panel asked its host for. The test reads this. */
window.panelRequests = [];

function findThreadEntrypoint(tools) {
  return tools.find((tool) =>
    tool._meta?.["openai/ui"]?.entrypoints?.some(
      ({ type }) => type === "thread",
    ),
  );
}

function contentPolicy({ connectDomains = [], resourceDomains = [] } = {}) {
  const from = (...sources) => [...sources, ...resourceDomains].join(" ");
  return [
    "default-src 'none'",
    `script-src ${from("'self'", "'unsafe-inline'")}`,
    `style-src ${from("'self'", "'unsafe-inline'")}`,
    `img-src ${from("'self'", "data:")}`,
    `media-src ${from("'self'", "data:")}`,
    `font-src ${from("'self'")}`,
    `connect-src ${connectDomains.join(" ") || "'none'"}`,
    "frame-src 'none'",
    "object-src 'none'",
  ].join("; ");
}

function withPolicy(html, csp) {
  const tag = `<meta http-equiv="Content-Security-Policy" content="${contentPolicy(csp)}">`;
  return /<head[^>]*>/i.test(html)
    ? html.replace(/<head[^>]*>/i, (head) => head + tag)
    : html.replace(/^\s*(<!doctype[^>]*>)?/i, (start) => start + tag);
}

function sizeFrame(frame, { width, height }) {
  frame.style.cssText = `width:${width}px;height:${height}px;border:0;flex:none`;
}

/**
 * Opens the panel the way a user does from a thread. With extras off, the host
 * sends only what plain MCP Apps defines. resultDelay holds back the tool result.
 */
window.openThreadPanel = async ({
  thread,
  session,
  extras = true,
  size = { width: 480, height: 760 },
  resultDelay = 0,
}) => {
  const mcp = (method, params) =>
    window.forwardToServer(thread, method, params);
  const call = ({ name, arguments: args, _meta }) =>
    mcp("tools/call", {
      name,
      arguments: args,
      _meta: { ..._meta, ...(extras && { "openai/session": session }) },
    });

  const { tools } = await mcp("tools/list", {});
  const entry = findThreadEntrypoint(tools);
  if (!entry) throw new Error("No tool offers a thread entrypoint.");
  const uri = getToolUiResourceUri(entry);
  const { contents } = await mcp("resources/read", { uri });
  const page = contents.find((item) => item.uri === uri);
  if (page?.mimeType !== RESOURCE_MIME_TYPE)
    throw new Error(`${uri} is served as ${page?.mimeType}.`);
  const modes = page._meta?.["openai/ui"]?.availableDisplayModes;
  if (modes && !modes.includes("fullscreen"))
    throw new Error("ChatGPT opens every entrypoint in fullscreen.");

  const frame = document.createElement("iframe");
  frame.title = `Fontcel live in ${thread}`;
  frame.setAttribute("sandbox", "allow-scripts allow-forms");
  sizeFrame(frame, size);
  document.body.append(frame);

  const context = {
    toolInfo: { tool: entry },
    theme: "light",
    displayMode: "fullscreen",
    availableDisplayModes: ["inline", "fullscreen"],
    containerDimensions: size,
    locale: "en-US",
    timeZone: "UTC",
    platform: "desktop",
    deviceCapabilities: { touch: false, hover: true },
    safeAreaInsets: { top: 0, right: 0, bottom: 0, left: 0 },
    ...(extras && { "openai/occludingRects": [] }),
  };
  const bridge = new AppBridge(
    null,
    { name: "Simulated ChatGPT", version: "1" },
    {
      serverTools: {},
      openLinks: {},
      message: { text: {} },
      updateModelContext: { text: {} },
    },
    { hostContext: context },
  );

  const visibility = new Map(
    tools.map((tool) => [
      tool.name,
      tool._meta?.ui?.visibility ?? ["model", "app"],
    ]),
  );
  const note = (kind, detail) =>
    window.panelRequests.push({ thread, at: Date.now(), kind, ...detail });
  bridge.oncalltool = async (params) => {
    const allowed = visibility.get(params.name)?.includes("app") ?? false;
    note("tool", { name: params.name, args: params.arguments, allowed });
    if (!allowed) throw new Error(`${params.name} is not available to apps.`);
    return call(params);
  };
  for (const kind of [
    "message",
    "openlink",
    "downloadfile",
    "updatemodelcontext",
    "requestdisplaymode",
  ])
    bridge[`on${kind}`] = async (params) => {
      note(kind, { params });
      return kind === "requestdisplaymode" ? { mode: "fullscreen" } : {};
    };

  const result = call({ name: entry.name, arguments: {} });
  const shown = new Promise((resolve, reject) => {
    bridge.oninitialized = async () => {
      try {
        await bridge.sendToolInput({ arguments: {} });
        const opened = await result;
        await new Promise((wake) => setTimeout(wake, resultDelay));
        await bridge.sendToolResult(opened);
        resolve(opened.structuredContent);
      } catch (error) {
        reject(error);
      }
    };
  });
  await bridge.connect(
    new PostMessageTransport(frame.contentWindow, frame.contentWindow),
  );
  frame.srcdoc = withPolicy(page.text, page._meta?.ui?.csp);
  panels.set(thread, { bridge, frame, context });
  return shown;
};

/** Changes part of what the host tells the panel, such as insets or occluding rects. */
window.changeHostContext = (thread, change) => {
  const panel = panels.get(thread);
  panel.context = { ...panel.context, ...change };
  if (change.containerDimensions)
    sizeFrame(panel.frame, change.containerDimensions);
  panel.bridge.setHostContext(panel.context);
};

/**
 * Opens the panel the way Claude does: the model calls a tool, the view starts in
 * the conversation, and moves beside it when the page asks for that and it can.
 */
window.openClaudePanel = async ({
  thread,
  sidePanel = true,
  beside = { width: 480, height: 760 },
}) => {
  const mcp = (method, params) =>
    window.forwardToServer(thread, method, params);
  const { tools } = await mcp("tools/list", {});
  const uses = (tool) => tool._meta?.ui?.visibility ?? ["model", "app"];
  const entry = tools.find(
    (tool) =>
      getToolUiResourceUri(tool)?.includes("panel") &&
      uses(tool).includes("model"),
  );
  if (!entry) throw new Error("The model has no tool that opens the panel.");
  const uri = getToolUiResourceUri(entry);
  const { contents } = await mcp("resources/read", { uri });
  const [page] = contents;

  const frame = document.createElement("iframe");
  frame.title = `Fontcel live in ${thread}`;
  frame.setAttribute("sandbox", "allow-scripts allow-forms");
  sizeFrame(frame, { width: 640, height: 0 });
  document.body.append(frame);
  const bridge = new AppBridge(
    null,
    { name: "Simulated Claude", version: "1" },
    { serverTools: {}, updateModelContext: { text: {} } },
    {
      hostContext: {
        displayMode: "inline",
        availableDisplayModes: ["inline", "fullscreen"],
        containerDimensions: { width: 640, maxHeight: 800 },
        platform: "desktop",
      },
    },
  );
  const panel = { bridge, frame, context: {}, mode: "inline" };
  panels.set(thread, panel);
  const move = () => {
    panel.mode = "fullscreen";
    sizeFrame(frame, beside);
    bridge.setHostContext({
      displayMode: "fullscreen",
      availableDisplayModes: ["inline", "fullscreen"],
      containerDimensions: beside,
      platform: "desktop",
      safeAreaInsets: { top: 0, right: 0, bottom: 0, left: 12 },
    });
  };
  bridge.onsizechange = ({ height }) => {
    if (panel.mode === "inline")
      sizeFrame(frame, { width: 640, height: Math.min(height ?? 0, 800) });
  };
  bridge.oncalltool = async (params) => {
    const tool = tools.find(({ name }) => name === params.name);
    if (!tool || !uses(tool).includes("app"))
      throw new Error(`${params.name} is not available to apps.`);
    window.panelRequests.push({
      thread,
      at: Date.now(),
      kind: "tool",
      name: params.name,
      allowed: true,
    });
    return mcp("tools/call", params);
  };
  bridge.onrequestdisplaymode = async () => {
    move();
    return { mode: panel.mode };
  };
  bridge.oninitialized = async () => {
    await bridge.sendToolInput({ arguments: {} });
    await bridge.sendToolResult(
      await mcp("tools/call", { name: entry.name, arguments: {} }),
    );
    if (sidePanel && page._meta?.ui?.preferredDisplayMode === "fullscreen")
      move();
  };
  await bridge.connect(
    new PostMessageTransport(frame.contentWindow, frame.contentWindow),
  );
  frame.srcdoc = withPolicy(page.text, page._meta?.ui?.csp);
  return entry.name;
};

window.panelMode = (thread) => panels.get(thread).mode;

/** Asks the panel to finish up. The frame stays until removeThreadPanel. */
window.tearDownThreadPanel = (thread) =>
  panels.get(thread).bridge.teardownResource({}, { timeout: 3000 });

window.removeThreadPanel = async (thread) => {
  const { bridge, frame } = panels.get(thread);
  panels.delete(thread);
  frame.remove();
  await bridge.close();
};
