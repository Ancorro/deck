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
  | { t: "sync"; seen: number }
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
  name: string; host: string; type: SessionType | string; label: string; title?: string; button?: string;
  chat?: boolean; deck?: boolean; running?: boolean; offline?: boolean; computer?: boolean; worktree?: boolean;
  created: number; activity?: number; state?: string; preview?: string; snippet?: string;
  project?: string; cwd?: string; folder?: string; model?: string; effort?: string;
  status?: string[]; options?: string[]; customTitle?: boolean;
  draft?: boolean; committing?: boolean; commitPromise?: Promise<string | null> | null;
};
type HostSeen = { name: string; online: boolean | null; sessions: Session[] };
type HostInfo = { name: string; aka?: string; led?: string; url?: string; web?: string; iroh?: string; current?: boolean; linked?: boolean; via?: string };
type AgentSpec = { id: string; name: string; glyph: string; effort?: string[]; modelHint?: string; noYolo?: boolean; noModelList?: boolean };
type ModelLevelKey = "weak" | "medium" | "big";
type ModelLevelSpec = { agent?: string; model?: string; effort?: string };
type ButtonItem = {
  id: string; label: string; type: string; text?: string; cwd?: string; host?: string; yolo?: boolean; fields?: string[];
  clean?: boolean; wsl?: boolean; bin?: string; pick_agent?: boolean; agents?: string[]; bins?: Record<string, string>;
  model_level?: ModelLevelKey | ""; model?: string;
};

// ---- the side pane beside Chat (PC) or over it (phone): one at a time ----
type Pane =
  | { k: "none" }
  | { k: "review"; shelf: boolean }
  | { k: "web" }
  | { k: "code" }
  | { k: "board" }
  | { k: "screen"; auto: boolean }
  | { k: "plugin"; id: string }
  | { k: "chat2" };
type PaneKind = Pane["k"];
type ViewMode = "deck" | "term" | "board";
type PairMode = "claim" | "wait" | "help";

// ---- settings that shape the page (/api/settings, cached in localStorage "deck-prefs") ----
type Layout = { name: string; id: string; layout?: Record<string, unknown>; sizes?: Record<string, number> };
type TabFolder = { id: string; title: string; open: boolean; tabs: string[] };
type Prefs = {
  agent: string; folder: string; yolo: boolean; theme: string; palette: string; font: number; pcfont: number;
  ui?: number; pcui?: number; uitext?: number; pcuitext?: number; session?: string; pcsession?: string;
  agents?: string[]; agent_specs?: AgentSpec[]; agentpick?: boolean; agentlast?: boolean; acp_command?: string; model?: Record<string, string>; model_levels?: Partial<Record<ModelLevelKey, ModelLevelSpec>>; effort?: Record<string, string>;
  chatjump?: boolean; chattools?: boolean; composer?: boolean; debug?: boolean; disabled_skills?: string[];
  fresh?: boolean; git_checkpoints?: boolean; hidekeys?: string[]; hosting?: boolean; hostshut?: string[]; js?: boolean;
  layout?: { nobottom?: boolean; [k: string]: unknown }; layouts?: Layout[]; notesname?: string; notesopen?: boolean;
  order?: string[]; padfullshut?: boolean; readernote?: boolean; scripts?: unknown; sendmode?: "now" | "queue" | string;
  sessionagents?: boolean; shelfagents?: boolean; shelfnew?: string; statusbar?: boolean; statusfmt?: string;
  statusitems?: string[]; stt_model?: string; tabfolders?: TabFolder[]; tabs?: string[]; thinkopen?: boolean;
  transcribe?: boolean; computer?: boolean; sampling?: Record<string, Record<string, unknown>>;
  [k: string]: unknown;
};
type PrefKey = keyof Prefs;

// ---- chat session view and composer menu state ----
type BtwItem = { id: string; q: string; text: string; status: BtwStatus; dismissed: boolean };
type ChatView = {
  name: string; box: HTMLElement; status: HTMLElement; stepsEl: HTMLElement; btwEl: HTMLElement;
  steps: Step[]; stepsShut: boolean; stepsExpanded: boolean;
  btws: BtwItem[]; btwIdx: number; orchestrator: boolean; userHistory: string[];
  msgs: Map<string, HTMLElement>; tools: Map<string, HTMLElement>; outs?: Map<string, EventOf<"tool_end">>;
  outbox: OutMsg[]; pendingStart: string | null; socket: WebSocket | null;
  scroll: number; atEnd: boolean; working?: boolean; turn?: number; barsKey?: string;
  failure?: HTMLElement | null; lastStatus?: EventOf<"status"> | null;
  log?: string; seen?: number; copy?: string[] | null; copySize?: number; copyTimer?: ReturnType<typeof setTimeout>;
  restored?: boolean; restoring?: boolean; reconnectTimer?: ReturnType<typeof setTimeout>;
};
type MenuReq = {
  rid: string; btn: HTMLElement; pop: HTMLElement; view: ChatView | null; target: string | null; isChat2: boolean;
  cacheKey?: string; liveId?: string | null; answered?: boolean;
};

// ---- composer: the two message boxes (main Chat and split chat), their menus, catalogs and palettes ----
type ComposerKey = "main" | "chat2";
type ComposerCtx = {
  isChat2: boolean; name: string | null; view: ChatView | null; pop: HTMLElement | null; msgbar: HTMLElement | null;
  bar: HTMLElement | null; upfile: HTMLInputElement | null;
};
type ModelInfo = { model?: string; displayName?: string };
type Provider = { id: string; name: string; glyph?: string; models?: ModelInfo[] };
type ModelVariant = { effort: string; model: string; displayName: string };
type ModelGroup = { baseName: string; model: string; variants: ModelVariant[] | null };
type SlashItem = { kind?: undefined; name: string; desc?: string; description?: string; source?: string; agents?: string[]; menu?: boolean };
type MentionItem = { kind: "session"; session: Session; name: string; handle: string; desc: string; source: string };
type PaletteItem = SlashItem | MentionItem;

// ---- single page state object (01-core.js S) ----
type State = {
  view: ViewMode;
  pane: Pane;
  buttons: ButtonItem[];
  sessions: Session[];
  hostsSeen: HostSeen[];
  syncSeen: string;
  term: XTerm | null;
  fit: XFit | null;
  ws: WebSocket | null;
  attached: string | null;
  reconnectTimer: ReturnType<typeof setTimeout> | number;
  chatNames: Set<string>;
  chatView: ChatView | null;
  menuReq: MenuReq | null;
  menuSession: string | null;
  led: string;
  prefs: Prefs;
  chat2Wanted: boolean;
  docDirty: boolean;
  codeDirty: boolean;
  renaming: boolean;
  hasAttachments: boolean;
  remoteHost: string;
};

// ---- board and shelf (deck/board.py, deck/shelf.py) ----
// Who saved a shelf item or posted a card (deck/sessions.py session_meta; a shelf turn adds its model).
type SessionMeta = {
  host?: string; session?: string; agent?: string; label?: string; title?: string; folder?: string; started?: number;
  conversation?: string; project?: string; computer?: boolean; model?: string;
};
type BoardKind = "note" | "link" | "list" | "status" | "alert";
type BoardCard = {
  id: string; key?: string; kind: BoardKind; title?: string; text?: string; url?: string; session?: string;
  x?: number; y?: number; z?: number; s?: number; at: number; deleted?: number; meta?: SessionMeta;
};
type ShelfKind = "turn" | "nl" | "doc" | "link" | "folder";
type ShelfFile = { name: string; type?: string; size?: number; host: string; path: string; linked?: boolean };
type ShelfItem = {
  id: string; kind: ShelfKind; text: string; title?: string; session?: string; at?: number; deleted?: number;
  folder?: string; url?: string; project?: string; main?: number; cut?: number; file?: ShelfFile;
  skill?: string; meta?: SessionMeta;
};
// Shelf items and files attached to the next message.
type AttachKind = "doc" | "link" | "upload" | "quote" | "nl" | "turn";
type Attachment = { id: string; kind: AttachKind; title?: string; text: string; open: boolean; fixed?: boolean;
  url?: string; from?: string; file?: ShelfFile; cut?: boolean };

// ---- Review display union ----
type ReviewDisplay =
  | { k: "pdf"; url: string }
  | { k: "image"; url: string }
  | { k: "docx"; text: string; url: string }
  | { k: "html"; text: string }
  | { k: "csv"; text: string; sep: string }
  | { k: "markdown"; text: string }
  | { k: "json"; text: string }
  | { k: "text"; text: string };

// ---- dictation: which engine the mic uses ----
type DictationBackend = "capacitor" | "webspeech" | "stream" | "post";

// ---- code editor & git panel (deck/code.py, deck/git.py, deck/api/shelf_board.py, deck/api/git.py) ----
type CodeRoot = { host: string; root: string };
type CodeEntry = { name: string; dir: boolean; heavy?: boolean; size?: number; link?: boolean };
type CodeListing = { root: string; path: string; entries: CodeEntry[]; more: number };
type CodeFileStat = { mtime: number; size: number };
type CodeFileRead =
  | { path: string; mtime: number; size: number; big: true; binary?: undefined; version?: undefined; text?: undefined; eol?: undefined; bom?: undefined }
  | { path: string; mtime: number; size: number; version?: string; binary: true; big?: undefined; text?: undefined; eol?: undefined; bom?: undefined }
  | { path: string; mtime: number; size: number; version: string; text: string; eol: "lf" | "crlf"; bom?: boolean; big?: undefined; binary?: undefined };
type CodeTextFile = Extract<CodeFileRead, { text: string }>;
type CodeWriteRes = { path: string; version: string; mtime: number; size: number };
type CodeConflictRes = { error?: string; conflict?: boolean; now?: CodeFileRead };

type GitFileEntry = {
  path: string; orig_path?: string; index: string; worktree: string; status: string;
  staged: boolean; unstaged: boolean; untracked: boolean; conflict?: boolean;
};
type GitStatus =
  | { is_repo: false; root: string }
  | {
    is_repo: true; root: string; name: string; branch: string; oid: string; upstream: string;
    ahead: number; behind: number; remote: string; public_hint: boolean; worktree: boolean;
    files: GitFileEntry[]; has_gh: boolean;
  };
type GitRepoStatus = Extract<GitStatus, { is_repo: true }>;
type GitDiffRes = {
  root: string; path: string; staged: boolean; base_ref: string; editable: boolean;
  base_text: string; text: string; patch: string; deleted: boolean;
  version?: string | null; eol?: "lf" | "crlf"; bom?: boolean;
  mtime?: number | null; size?: number | null; binary?: boolean; big?: boolean;
};
type GitCheckpoint = { ref: string; session: string; turn: number; tree: string; commit: string; ts: number; label: string };
type GitCheckpointsRes = { checkpoints: GitCheckpoint[] };
type GitCommitRes = { oid: string; output: string; status: GitStatus };
type GitPullRes = { output: string; status: GitStatus };
type GitPushRes =
  | { needs_confirm: true; visibility: string; remote: string; message: string; output?: undefined; status?: undefined }
  | { needs_confirm?: undefined; output: string; status: GitStatus };
type GitPrRes = { url: string; output: string };
type GitRestoreRes = { restored: string; safety: GitCheckpoint | null; status: GitStatus };
type GitActionRes = { status?: GitStatus; output?: string; oid?: string; needs_confirm?: boolean; message?: string; url?: string };

type CodeTab = {
  key: string; host: string; root: string; path: string; name: string;
  state: CmEditorState | null; dirty: boolean;
  version?: string; eol?: "lf" | "crlf"; bom?: boolean; saved?: string; mtime?: number; size?: number;
  note?: string | null; deleted?: boolean; readOnly?: boolean; scroll?: number; conflictVer?: string | null;
  canDiff?: boolean | null; diffOn?: boolean; diffStaged?: boolean; diffBase?: string | null; diffReq?: number;
};

// ---- CodeMirror (loaded dynamically via index.html importmap) ----
type CmExtension = { readonly __cmExt?: unique symbol };
type CmStateEffect = { readonly __cmEff?: unique symbol };
interface CmText {
  readonly length: number;
  readonly lines: number;
  toString(): string;
  line(n: number): { from: number; to: number };
  lineAt(pos: number): { number: number; from: number; to: number };
}
interface CmEditorState {
  readonly doc: CmText;
  readonly selection: { main: { from: number; to: number; head: number; empty: boolean } };
  sliceDoc(from: number, to: number): string;
  update(spec: {
    changes?: { from: number; to: number; insert: string };
    effects?: CmStateEffect | CmStateEffect[];
    selection?: { anchor: number };
  }): { state: CmEditorState };
}
interface CmCompartment {
  of(ext: CmExtension | CmExtension[]): CmExtension;
  reconfigure(ext: CmExtension | CmExtension[]): CmStateEffect;
}
interface CmEditorView {
  readonly state: CmEditorState;
  readonly dom: HTMLElement;
  readonly scrollDOM: HTMLElement;
  setState(state: CmEditorState): void;
  dispatch(spec: {
    changes?: { from: number; to: number; insert: string };
    effects?: CmStateEffect | CmStateEffect[];
    selection?: { anchor: number };
  }): void;
  focus(): void;
}
type CmKeyBinding = { key?: string; preventDefault?: boolean; run?: () => boolean };
type CmLib = {
  state: {
    EditorState: {
      create(cfg: { doc?: string; extensions?: CmExtension[] }): CmEditorState;
      allowMultipleSelections: { of(v: boolean): CmExtension };
      readOnly: { of(v: boolean): CmExtension };
    };
    Compartment: new () => CmCompartment;
  };
  view: {
    EditorView: (new (cfg: { state: CmEditorState }) => CmEditorView) & {
      editable: { of(v: boolean): CmExtension };
      lineWrapping: CmExtension;
      theme(spec: Record<string, Record<string, string>>, opts?: { dark?: boolean }): CmExtension;
      updateListener: { of(fn: (u: { docChanged: boolean }) => void): CmExtension };
      scrollIntoView(pos: number, opts?: { y?: string }): CmStateEffect;
    };
    keymap: { of(bindings: CmKeyBinding[]): CmExtension };
    lineNumbers: (this: void) => CmExtension;
    highlightActiveLine: (this: void) => CmExtension;
    highlightActiveLineGutter: (this: void) => CmExtension;
    drawSelection: (this: void) => CmExtension;
    highlightSpecialChars: (this: void) => CmExtension;
    rectangularSelection: (this: void) => CmExtension;
    crosshairCursor: (this: void) => CmExtension;
    dropCursor: (this: void) => CmExtension;
  };
  commands: {
    history: (this: void) => CmExtension;
    defaultKeymap: CmKeyBinding[];
    historyKeymap: CmKeyBinding[];
    indentWithTab: CmKeyBinding;
  };
  language: {
    StreamLanguage: { define(parser: unknown): CmExtension };
    HighlightStyle: { define(specs: { tag: unknown[]; color?: string; fontStyle?: string; fontWeight?: string; textDecoration?: string }[]): unknown };
    syntaxHighlighting: (this: void, style: unknown) => CmExtension;
    foldGutter: (this: void) => CmExtension;
    foldKeymap: CmKeyBinding[];
    indentOnInput: (this: void) => CmExtension;
    bracketMatching: (this: void) => CmExtension;
    indentUnit: { of(unit: string): CmExtension };
  };
  search: {
    highlightSelectionMatches: (this: void) => CmExtension;
    searchKeymap: CmKeyBinding[];
  };
  autocomplete: {
    closeBrackets: (this: void) => CmExtension;
    closeBracketsKeymap: CmKeyBinding[];
  };
  merge: {
    unifiedMergeView(cfg: {
      original: string; highlightChanges?: boolean; gutter?: boolean;
      mergeControls?: boolean; allowInlineDiffs?: boolean; collapseUnchanged?: { margin: number; minSize: number };
    }): CmExtension;
    goToPreviousChunk: (this: void, view: CmEditorView) => boolean;
    goToNextChunk: (this: void, view: CmEditorView) => boolean;
  };
  highlight: {
    tags: Record<string, unknown> & {
      special(t: unknown): unknown; function(t: unknown): unknown;
      definition(t: unknown): unknown; standard(t: unknown): unknown;
    };
  };
};

declare module "@codemirror/state" {
  export const EditorState: CmLib["state"]["EditorState"];
  export const Compartment: CmLib["state"]["Compartment"];
}
declare module "@codemirror/view" {
  export const EditorView: CmLib["view"]["EditorView"];
  export const keymap: CmLib["view"]["keymap"];
  export const lineNumbers: CmLib["view"]["lineNumbers"];
  export const highlightActiveLine: CmLib["view"]["highlightActiveLine"];
  export const highlightActiveLineGutter: CmLib["view"]["highlightActiveLineGutter"];
  export const drawSelection: CmLib["view"]["drawSelection"];
  export const highlightSpecialChars: CmLib["view"]["highlightSpecialChars"];
  export const rectangularSelection: CmLib["view"]["rectangularSelection"];
  export const crosshairCursor: CmLib["view"]["crosshairCursor"];
  export const dropCursor: CmLib["view"]["dropCursor"];
}
declare module "@codemirror/commands" {
  export const history: CmLib["commands"]["history"];
  export const defaultKeymap: CmLib["commands"]["defaultKeymap"];
  export const historyKeymap: CmLib["commands"]["historyKeymap"];
  export const indentWithTab: CmLib["commands"]["indentWithTab"];
}
declare module "@codemirror/language" {
  export const StreamLanguage: CmLib["language"]["StreamLanguage"];
  export const HighlightStyle: CmLib["language"]["HighlightStyle"];
  export const syntaxHighlighting: CmLib["language"]["syntaxHighlighting"];
  export const foldGutter: CmLib["language"]["foldGutter"];
  export const foldKeymap: CmLib["language"]["foldKeymap"];
  export const indentOnInput: CmLib["language"]["indentOnInput"];
  export const bracketMatching: CmLib["language"]["bracketMatching"];
  export const indentUnit: CmLib["language"]["indentUnit"];
}
declare module "@codemirror/search" {
  export const highlightSelectionMatches: CmLib["search"]["highlightSelectionMatches"];
  export const searchKeymap: CmLib["search"]["searchKeymap"];
}
declare module "@codemirror/autocomplete" {
  export const closeBrackets: CmLib["autocomplete"]["closeBrackets"];
  export const closeBracketsKeymap: CmLib["autocomplete"]["closeBracketsKeymap"];
}
declare module "@codemirror/merge" {
  export const unifiedMergeView: CmLib["merge"]["unifiedMergeView"];
  export const goToPreviousChunk: CmLib["merge"]["goToPreviousChunk"];
  export const goToNextChunk: CmLib["merge"]["goToNextChunk"];
}
declare module "@lezer/highlight" {
  export const tags: CmLib["highlight"]["tags"];
}
declare module "@codemirror/lang-javascript" { export function javascript(opts?: { jsx?: boolean; typescript?: boolean }): CmExtension; }
declare module "@codemirror/lang-python" { export function python(): CmExtension; }
declare module "@codemirror/lang-json" { export function json(): CmExtension; }
declare module "@codemirror/lang-markdown" { export function markdown(): CmExtension; }
declare module "@codemirror/lang-html" { export function html(): CmExtension; }
declare module "@codemirror/lang-css" { export function css(): CmExtension; }
declare module "@codemirror/lang-cpp" { export function cpp(): CmExtension; }
declare module "@codemirror/lang-rust" { export function rust(): CmExtension; }
declare module "@codemirror/lang-go" { export function go(): CmExtension; }
declare module "@codemirror/lang-java" { export function java(): CmExtension; }
declare module "@codemirror/lang-yaml" { export function yaml(): CmExtension; }
declare module "@codemirror/lang-xml" { export function xml(): CmExtension; }
declare module "@codemirror/lang-sql" { export function sql(): CmExtension; }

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
interface CapacitorPlugin { [method: string]: (...a: unknown[]) => Promise<Record<string, unknown>> }
interface Window {
  Capacitor?: { Plugins: Record<string, CapacitorPlugin | undefined> };
  SpeechRecognition?: new () => Record<string, unknown>;
  webkitSpeechRecognition?: new () => Record<string, unknown>;
  webkitAudioContext?: typeof AudioContext;
  katex?: typeof katex;
  mermaid?: { initialize(o: Record<string, unknown>): void; render(id: string, src: string): Promise<{ svg: string }> };
  hljs?: unknown;
  showSaveFilePicker?: (opts: { suggestedName?: string; [k: string]: unknown }) => Promise<SavePickerFile>;
  deckScreen?: { follow(host: string, start: boolean): Promise<void>; onShow(view: string): void };
}

// ---- page wire shapes (deck/settings.py hosts()) ----
type HostsInfo = { current: string; alias: string; led: string; palette: string[]; pad: string[]; hosts: HostInfo[] };
type SavePickerFile = { name: string; createWritable(): Promise<WritableStream<Uint8Array>> };

// ---- service worker (sw.js): the parts it uses; the DOM lib has no worker types ----
type SwEvent = Event & { waitUntil(p: Promise<unknown>): void };
type SwFetchEvent = SwEvent & { request: Request; respondWith(r: Promise<Response>): void };
interface SwScope {
  skipWaiting(): Promise<void>;
  clients: { claim(): Promise<void> };
  addEventListener(type: "install" | "activate", fn: (e: SwEvent) => void): void;
  addEventListener(type: "fetch", fn: (e: SwFetchEvent) => void): void;
}
