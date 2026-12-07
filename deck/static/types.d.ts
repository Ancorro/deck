// Ambient types for the page scripts (tsc --checkJs, tsconfig.json): the wire unions, the page's own unions, and the
// CDN globals that index.html loads from <script> tags rather than imports.

// ---- chat events: one line of <session>.jsonl each (deck/bridge/__init__.py), pushed over /ws/<session>?mode=chat ----
type Step = { title: string; status: "done" | "in_progress" | "pending" | "skipped" | "failed" };
type Block =
  | { kind: "text" | "think"; text: string }
  | { kind: "tool"; id: string; name: string; args?: Record<string, unknown> }
  | { kind: "file"; name: string; mime?: string; size?: number; file?: string; err?: string }
  | { kind: "steps"; items: Step[] };
type BtwStatus = "working" | "done" | "error";
type ChatEvent = { ts?: number } & (
  | { t: "clear"; log?: string }
  | { t: "user"; text: string; from?: string; raw?: string }
  | { t: "delta"; m: string; i: number; kind: "text" | "think"; d: string }
  | { t: "msg"; m: string; blocks?: Block[] }
  | { t: "tool_end"; id: string; out?: string; err?: boolean }
  | { t: "state"; s: string }
  | { t: "note"; text: string; err?: boolean }
  | { t: "name"; text: string }
  | { t: "status"; parts: string[]; mode?: string; orchestrator?: boolean }
  | { t: "ask"; id: string; title: string; options?: string[]; multi?: boolean; other?: boolean; skip?: boolean }
  | { t: "answered"; id: string; choice?: string; how?: string }
  | { t: "queued"; id: string; text: string; keys?: boolean | ("sendnow" | "edit")[]; from?: string }
  | { t: "unqueued"; id: string }
  | { t: "steps"; items: Step[] }
  | { t: "hidden"; why: string; text: string }
  | { t: "checkpoint" }
  | { t: "menu"; rid: string; id?: string; title?: string; options?: string[]; message?: string }
  | { t: "btw"; id: string; q?: string; text?: string; status?: BtwStatus }
  | { t: "btw_delta"; id: string; d: string }
  | { t: "btw_dismiss"; id: string }
);
type EventOf<T extends ChatEvent["t"]> = Extract<ChatEvent, { t: T }>;

// ---- what the page sends on a session's socket (deck/api/terminal.py) ----
type AnswerValue = string | string[] | { other: string } | null;
type OutMsg =
  | { t: "in"; d: string }
  | { t: "say"; d: string; via: string; now?: boolean }
  | { t: "resize"; cols: number; rows: number }
  | { t: "scroll"; lines: number }
  | { t: "prevprompt" }
  | { t: "abort" }
  | { t: "answer"; id: string; value: AnswerValue }
  | { t: "menu"; text: string; rid: string }
  | { t: "sendnow" }
  | { t: "unhold" }
  | { t: "btw_abort"; id: string }
  | { t: "btw_dismiss"; id: string };

// ---- sessions (/api/sessions/all, named host/name on the page) ----
type AgentType = "claude" | "codex" | "opencode" | "pi" | "agy" | "acp";
type SessionType = AgentType | "shell" | "terminal";
type Session = {
  name: string; host: string; type: SessionType | string; label: string; title?: string;
  chat?: boolean; deck?: boolean; running?: boolean; offline?: boolean; computer?: boolean; worktree?: boolean;
  created: number; activity?: number; state?: string; preview?: string; snippet?: string;
  project?: string; cwd?: string; folder?: string; model?: string; effort?: string;
  status?: string[]; options?: string[]; customTitle?: boolean;
  draft?: boolean; committing?: boolean; commitPromise?: Promise<string | null> | null;
};
type HostSeen = { name: string; online: boolean | null; sessions: Session[] };
type AgentSpec = { id: string; name: string; glyph: string; effort?: string[]; modelHint?: string; noYolo?: boolean; noModelList?: boolean };

// ---- the side pane beside Chat (PC) or over it (phone): one at a time ----
type Pane =
  | { k: "none" }
  | { k: "review" }
  | { k: "web" }
  | { k: "code" }
  | { k: "board" }
  | { k: "screen"; auto: boolean }
  | { k: "plugin"; id: string }
  | { k: "chat2" };
type PaneKind = Pane["k"];

// ---- board and shelf (deck/board.py, deck/shelf.py) ----
type BoardKind = "note" | "link" | "list" | "status" | "alert";
type BoardCard = {
  id: string; key?: string; kind: BoardKind; title?: string; text?: string; url?: string; session?: string;
  x?: number; y?: number; z?: number; s?: number; at: number; deleted?: number; meta?: Record<string, unknown>;
};
type ShelfKind = "turn" | "nl" | "doc" | "link" | "folder";
type ShelfFile = { name: string; type?: string; size?: number; host: string; path: string; linked?: boolean };
type ShelfItem = {
  id: string; kind: ShelfKind; text?: string; title?: string; session?: string; at?: number; deleted?: number;
  folder?: string; url?: string; project?: string; main?: number; cut?: boolean; file?: ShelfFile; meta?: Record<string, unknown>;
};
// Shelf items and files attached to the next message.
type AttachKind = "doc" | "link" | "upload" | "quote" | "nl" | "turn";
type Attachment = { id: string; kind: AttachKind; title?: string; text: string; open: boolean; fixed?: boolean;
  url?: string; from?: string; file?: ShelfFile; cut?: boolean };

// ---- dictation: which engine the mic uses ----
type DictationBackend = "capacitor" | "webspeech" | "stream" | "post";

// ---- CDN globals (index.html <script> tags) ----
interface XTerm {
  options: { theme?: unknown; fontSize?: number; fontFamily?: string };
  cols: number; rows: number; textarea: HTMLTextAreaElement;
  buffer: { active: { type: string } };
  loadAddon(a: unknown): void; open(el: HTMLElement): void; write(d: string | Uint8Array): void; reset(): void;
  scrollLines(n: number): void; dispose(): void; onData(fn: (d: string) => void): void;
}
interface XFit { fit(): void }
declare const Terminal: new (opts: Record<string, unknown>) => XTerm;
declare const FitAddon: { FitAddon: new () => XFit };
declare const WebLinksAddon: { WebLinksAddon: new (fn: (ev: MouseEvent, url: string) => void) => unknown };
declare const katex: { renderToString(s: string, opts?: Record<string, unknown>): string };
interface CapacitorPlugin { [method: string]: (...a: any[]) => Promise<any> }
interface Window {
  Capacitor?: { Plugins: Record<string, CapacitorPlugin | undefined> };
  SpeechRecognition?: new () => any;
  webkitSpeechRecognition?: new () => any;
  webkitAudioContext?: typeof AudioContext;
  katex?: typeof katex;
  mermaid?: any;
  hljs?: any;
  chrome?: { webview?: { postMessage(m: unknown): void; addEventListener(t: string, fn: (e: MessageEvent) => void): void } };
  deckHost?: unknown;
  showSaveFilePicker?: (opts: Record<string, unknown>) => Promise<any>;
}
