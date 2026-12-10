// OpenCode plugin: the only tool surface LoreLibrary gives the model.
// The model has no shell and no file access. Every tool is a loopback call to the service's runtime
// API, authenticated by a per-run token that binds the session to one library and one mode
// ("generate": read sources and write wiki drafts; "ask": search the wiki and read sources).
const API = process.env.LORE_RUNTIME_API_URL;
const TOKEN = process.env.LORE_RUNTIME_TOKEN;

async function call(path, body) {
  const res = await fetch(API + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "content-type": "application/json", authorization: "Bearer " + TOKEN },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`${path} -> HTTP ${res.status}: ${text.slice(0, 500)}`);
  return text;
}

const GENERATE = {
  list_inputs: {
    description: "List the raw source documents available for the wiki (source UUID, file name, line count).",
    args: {},
    async execute() {
      return { title: "list_inputs", output: await call("/inputs") };
    },
  },
  read_input: {
    description:
      "Read a raw source document as numbered lines (1-based). Input: source_id (the source UUID from list_inputs), " +
      "start_line, end_line (inclusive, at most 200 lines per call). Cite exactly these numbers.",
    args: {
      source_id: { type: "string", description: "Source UUID, as listed by list_inputs" },
      start_line: { type: "number", description: "First line, 1-based" },
      end_line: { type: "number", description: "Last line, inclusive" },
    },
    async execute(args) {
      const out = await call("/inputs/read", args);
      return { title: `read_input: ${args.source_id}#L${args.start_line}-L${args.end_line}`, output: out };
    },
  },
  write_wiki: {
    description: "Write (or overwrite) one wiki article draft. Input: filename and the full Markdown content.",
    args: {
      filename: { type: "string", description: "Article file name, e.g. 03-supplier-qualification.md" },
      content: { type: "string", description: "Complete Markdown text of the article" },
    },
    async execute(args) {
      const out = await call("/wiki", args);
      return { title: `write_wiki: ${args.filename}`, output: out };
    },
  },
  read_wiki: {
    description: "Read one wiki article draft as it is stored now (for repair passes).",
    args: { filename: { type: "string", description: "Article file name" } },
    async execute(args) {
      const out = await call(`/wiki/${encodeURIComponent(args.filename)}`);
      return { title: `read_wiki: ${args.filename}`, output: out };
    },
  },
  write_plan: {
    description: "Save the wiki plan. Input: an object with a `topics` array of {slug, title, sources, scope}.",
    args: { plan: { type: "object", description: "{topics: [{slug, title, sources, scope}]}" } },
    async execute(args) {
      const out = await call("/plan", { plan: args.plan });
      return { title: "write_plan", output: out };
    },
  },
};

const ASK = {
  search: {
    description:
      "Search the library's AI Wiki (BM25 full text). Input: a short keyword query (2-8 terms), optional top_k " +
      "(default 5). Returns ranked wiki hits; each hit lists source_refs (raw document line spans) that back it. " +
      "Confirm a fact with read_source before you state it.",
    args: {
      query: { type: "string", description: "BM25 keyword query" },
      top_k: { type: "number", description: "Max hits, default 5" },
    },
    async execute(args) {
      const out = await call("/search", { query: args.query, top_k: args.top_k ?? 5 });
      return { title: `search: ${args.query}`, output: out };
    },
  },
  read_source: {
    description:
      "Read raw source lines named by a source_ref of a search hit. Input: source_id, start_line, end_line " +
      "(1-based inclusive). Returns the exact original text and whether the stored file still matches its " +
      "recorded SHA-256. A failed status means the citation is not valid evidence.",
    args: {
      source_id: { type: "string", description: "Source UUID, as listed by list_inputs" },
      start_line: { type: "number", description: "First line (1-based)" },
      end_line: { type: "number", description: "Last line, inclusive" },
    },
    async execute(args) {
      const out = await call("/resolve", { source_ref: args });
      return { title: `read_source: ${args.source_id}#L${args.start_line}-L${args.end_line}`, output: out };
    },
  },
};

export const LoreLibraryPlugin = async () => ({
  tool: process.env.LORE_RUNTIME_MODE === "generate" ? GENERATE : ASK,
});
