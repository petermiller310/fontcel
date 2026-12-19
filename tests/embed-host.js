// Minimal MCP Apps host for the integration test. The editor runs in a sandboxed
// iframe and all tool calls cross postMessage before reaching the real server.
import {
  AppBridge,
  PostMessageTransport,
} from "@modelcontextprotocol/ext-apps/app-bridge";

window.mountFontcel = async ({ project, html, hostContext }) => {
  const frame = document.createElement("iframe");
  frame.title = "Embedded Fontcel";
  frame.setAttribute("sandbox", "allow-scripts allow-forms");
  frame.style.cssText = "width:100%;height:100vh;border:0";
  document.body.append(frame);
  window.fontcelSizeEvents = [];
  const bridge = new AppBridge(
    null,
    { name: "Fontcel test host", version: "1" },
    { serverTools: {}, updateModelContext: { text: {} } },
    hostContext ? { hostContext } : undefined,
  );
  window.showFontcel = (args) => bridge.sendToolInput({ arguments: args });
  window.setFontcelHostContext = (ctx) => bridge.setHostContext(ctx);
  bridge.onsizechange = (size) => window.fontcelSizeEvents.push(size);
  bridge.oncalltool = (params) => window.forwardFontcelTool(params);
  bridge.onupdatemodelcontext = async ({ content }) => {
    window.latestFontcelContext = JSON.parse(content[0].text);
    return {};
  };
  bridge.oninitialized = () =>
    bridge.sendToolInput({ arguments: { project_id: project } });
  await bridge.connect(
    new PostMessageTransport(frame.contentWindow, frame.contentWindow),
  );
  frame.srcdoc = html;
};
