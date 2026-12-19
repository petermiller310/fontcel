/**
 * Lightweight MCP Apps (JSON-RPC 2.0 over postMessage) and browser Streamable
 * HTTP (/mcp) client. Speaks the exact MCP Apps 2026-01-26 wire protocol
 * without bundling Zod, Ajv, or duplicate MCP SDK stacks into offline HTML.
 */

export const MCP_APPS_PROTOCOL_VERSION = "2026-01-26";

export interface McpContentBlock {
  type: string;
  text?: string;
}

export interface McpToolResult {
  content?: McpContentBlock[];
  structuredContent?: Record<string, unknown>;
  isError?: boolean;
}

export interface McpHostContext extends Record<string, unknown> {
  displayMode?: "inline" | "fullscreen" | "pip";
  availableDisplayModes?: string[];
  safeAreaInsets?: {
    top?: number;
    right?: number;
    bottom?: number;
    left?: number;
  };
}

export interface McpHostCapabilities extends Record<string, unknown> {
  updateModelContext?: Record<string, unknown>;
  serverTools?: Record<string, unknown>;
}

export interface McpAppHandlers {
  onToolInput?: (params: { arguments?: Record<string, unknown> }) => void;
  onToolResult?: (result: McpToolResult) => void;
  onHostContextChanged?: (context: McpHostContext) => void;
  onTeardown?: () => void;
}

interface JsonRpcMessage {
  jsonrpc: "2.0";
  id?: number | string;
  method?: string;
  params?: Record<string, unknown>;
  result?: unknown;
  error?: { code?: number; message?: string };
}

interface PendingRequest {
  resolve: (value: unknown) => void;
  reject: (reason: Error) => void;
  timer?: number;
}

export function unwrapToolResult<R>(raw: unknown): R {
  if (!raw || typeof raw !== "object") {
    throw new Error("Tool response contains no data.");
  }
  const result = raw as McpToolResult;
  const text = result.content?.find(
    (item) => item.type === "text" && typeof item.text === "string",
  )?.text;
  if (result.isError) {
    throw new Error(text || "Tool call failed.");
  }
  if (result.structuredContent !== undefined) {
    return result.structuredContent as R;
  }
  if (text !== undefined) {
    return JSON.parse(text) as R;
  }
  throw new Error("Tool response contains no data.");
}

let httpSeq = 1;

/** Call a Fontcel tool over the local stateless Streamable HTTP /mcp route. */
export async function callHttpTool<R>(
  name: string,
  args: Record<string, unknown>,
  timeoutMs = 15000,
): Promise<R> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(new URL("/mcp", location.href), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json, text/event-stream",
      },
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: httpSeq++,
        method: "tools/call",
        params: { name, arguments: args },
      }),
      signal: controller.signal,
    });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status} from /mcp.`);
    }
    const contentType = response.headers.get("content-type") ?? "";
    let payload: JsonRpcMessage | undefined;
    if (contentType.includes("text/event-stream")) {
      const body = await response.text();
      for (const line of body.split(/\r?\n/)) {
        if (!line.startsWith("data:")) continue;
        const chunk = line.slice(5).trim();
        if (!chunk) continue;
        const parsed = JSON.parse(chunk) as JsonRpcMessage;
        if ("result" in parsed || "error" in parsed) payload = parsed;
      }
    } else {
      payload = (await response.json()) as JsonRpcMessage;
    }
    if (!payload) throw new Error("Empty JSON-RPC response from /mcp.");
    if (payload.error) {
      throw new Error(payload.error.message || "Tool call failed.");
    }
    return unwrapToolResult<R>(payload.result);
  } finally {
    window.clearTimeout(timer);
  }
}

/** Embedded MCP Apps client over JSON-RPC 2.0 `window.parent.postMessage`. */
export class McpAppClient {
  private nextId = 1;
  private pending = new Map<number, PendingRequest>();
  private hostContext: McpHostContext = {};
  private hostCapabilities: McpHostCapabilities = {};
  private closed = false;
  private readonly handlers: McpAppHandlers;
  private readonly onMessage: (event: MessageEvent) => void;

  constructor(handlers: McpAppHandlers = {}) {
    this.handlers = handlers;
    this.onMessage = (event: MessageEvent) => this.handleMessage(event);
  }

  getHostContext(): McpHostContext {
    return this.hostContext;
  }

  getHostCapabilities(): McpHostCapabilities {
    return this.hostCapabilities;
  }

  async connect(
    appInfo: { name: string; version: string },
    appCapabilities: Record<string, unknown>,
    timeoutMs = 15000,
  ): Promise<void> {
    window.addEventListener("message", this.onMessage);
    try {
      const init = (await this.request(
        "ui/initialize",
        {
          appInfo,
          appCapabilities,
          protocolVersion: MCP_APPS_PROTOCOL_VERSION,
        },
        timeoutMs,
      )) as {
        hostCapabilities?: McpHostCapabilities;
        hostContext?: McpHostContext;
      };
      this.hostCapabilities = init?.hostCapabilities ?? {};
      this.hostContext = init?.hostContext ?? {};
      this.notify("ui/notifications/initialized");
    } catch (err) {
      this.close();
      throw err;
    }
  }

  async callTool<R>(
    name: string,
    args: Record<string, unknown>,
    timeoutMs = 30000,
  ): Promise<R> {
    const raw = await this.request(
      "tools/call",
      { name, arguments: args },
      timeoutMs,
    );
    return unwrapToolResult<R>(raw);
  }

  sendSizeChanged(size: { width?: number; height?: number }): void {
    this.notify("ui/notifications/size-changed", size);
  }

  async requestDisplayMode(mode: "inline" | "fullscreen" | "pip") {
    return this.request("ui/request-display-mode", { mode });
  }

  async updateModelContext(text: string): Promise<void> {
    await this.request("ui/update-model-context", {
      content: [{ type: "text", text }],
    });
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    window.removeEventListener("message", this.onMessage);
    for (const req of this.pending.values()) {
      if (req.timer !== undefined) window.clearTimeout(req.timer);
      req.reject(new Error("MCP App connection closed."));
    }
    this.pending.clear();
  }

  private post(message: JsonRpcMessage): void {
    if (this.closed) return;
    window.parent.postMessage(message, "*");
  }

  private notify(method: string, params?: Record<string, unknown>): void {
    const msg: JsonRpcMessage =
      params !== undefined
        ? { jsonrpc: "2.0", method, params }
        : { jsonrpc: "2.0", method };
    this.post(msg);
  }

  private request(
    method: string,
    params: Record<string, unknown>,
    timeoutMs = 30000,
  ): Promise<unknown> {
    if (this.closed) return Promise.reject(new Error("MCP App is closed."));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = window.setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Request ${method} timed out.`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.post({ jsonrpc: "2.0", id, method, params });
    });
  }

  private handleMessage(event: MessageEvent): void {
    if (event.source !== window.parent) return;
    const data = event.data as JsonRpcMessage | null;
    if (!data || typeof data !== "object" || data.jsonrpc !== "2.0") return;

    // Response to one of our outgoing requests
    if (
      typeof data.id === "number" &&
      !data.method &&
      ("result" in data || "error" in data)
    ) {
      const entry = this.pending.get(data.id);
      if (!entry) return;
      this.pending.delete(data.id);
      if (entry.timer !== undefined) window.clearTimeout(entry.timer);
      if (data.error) {
        entry.reject(new Error(data.error.message || "Host request failed."));
      } else {
        entry.resolve(data.result);
      }
      return;
    }

    // Incoming host requests (must send a JSON-RPC reply)
    if (data.id !== undefined && data.method) {
      if (data.method === "ui/resource-teardown") {
        this.handlers.onTeardown?.();
        this.post({ jsonrpc: "2.0", id: data.id, result: {} });
        this.close();
        return;
      }
      if (data.method === "ping") {
        this.post({ jsonrpc: "2.0", id: data.id, result: {} });
        return;
      }
      this.post({
        jsonrpc: "2.0",
        id: data.id,
        error: { code: -32601, message: `Unsupported method: ${data.method}` },
      });
      return;
    }

    // Incoming host notifications
    const params = data.params ?? {};
    switch (data.method) {
      case "ui/notifications/tool-input":
        this.handlers.onToolInput?.(
          params as { arguments?: Record<string, unknown> },
        );
        break;
      case "ui/notifications/tool-result":
        this.handlers.onToolResult?.(params as McpToolResult);
        break;
      case "ui/notifications/host-context-changed":
        this.hostContext = { ...this.hostContext, ...params };
        this.handlers.onHostContextChanged?.(this.hostContext);
        break;
      default:
        break;
    }
  }
}

export function base64ToBytes(b64: string): Uint8Array<ArrayBuffer> {
  const binary = atob(b64);
  const bytes = new Uint8Array(new ArrayBuffer(binary.length));
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

interface SnapshotPart {
  gzip_base64: string;
  continuation: string | null;
}

/** Older servers return the ordinary snapshot even when compression is requested. */
export async function readSnapshot<R>(
  send: (args: Record<string, unknown>) => Promise<unknown>,
  args: Record<string, unknown>,
): Promise<R> {
  if (typeof DecompressionStream === "undefined")
    return (await send(args)) as R;
  const first = await send({ ...args, transport: "gzip" });
  if (!first || typeof first !== "object" || !("gzip_base64" in first))
    return first as R;
  let part = first as SnapshotPart;
  const chunks = [base64ToBytes(part.gzip_base64)];
  while (part.continuation) {
    part = (await send({ transport: part.continuation })) as SnapshotPart;
    chunks.push(base64ToBytes(part.gzip_base64));
  }
  const stream = new Blob(chunks)
    .stream()
    .pipeThrough(new DecompressionStream("gzip"));
  return (await new Response(stream).json()) as R;
}
