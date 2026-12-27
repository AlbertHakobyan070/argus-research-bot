// The console API (spec §2.7). Every call carries `Authorization: tma <initData>`; a non-2xx answer
// throws ApiError with the server's {error: {code, message}}.
import { authData } from "./auth.js";

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

const UNREACHABLE = "the tunnel may have restarted — reopen the console from the menu button";

/** No answer, or one that cannot be read (a dropped tunnel, a proxy's error page): ApiError(0, "network"). */
export const network = (what) => new ApiError(0, "network", `${what}; ${UNREACHABLE}`);

/** `raw`: a Blob sent as is (an upload chunk), instead of a JSON `body`; `keepalive`: it goes out though the page closes. */
export async function api(path, { method = "GET", body, raw, keepalive = false } = {}) {
  const headers = { Authorization: `tma ${authData()}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (raw !== undefined) headers["Content-Type"] = "application/octet-stream";
  let r;
  try {
    r = await fetch(path, { method, headers, keepalive, body: raw !== undefined ? raw : body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    throw network(`the console could not reach the bot (${e.message})`);
  }
  const json = (r.headers.get("Content-Type") || "").includes("application/json");
  let data;
  try {
    data = json ? await r.json() : await r.text();
  } catch (e) {
    throw network(`the answer to ${method} ${path.split("?")[0]} could not be read (${e.message})`);
  }
  if (!r.ok) {
    const err = json ? data?.error : null;           // the console's own refusals are always JSON
    if (!err) throw network(`the bot did not answer (HTTP ${r.status} ${r.statusText}, not the console's own error)`);
    throw new ApiError(r.status, err.code, err.message);
  }
  return data;
}

const enc = encodeURIComponent;
export const get = {
  me: () => api("/api/me"),
  runs: (limit = 50) => api(`/api/runs?limit=${limit}`),
  run: (id) => api(`/api/runs/${enc(id)}`),
  events: (id, after) => api(`/api/runs/${enc(id)}/events?after=${after}`),
  report: (id) => api(`/api/runs/${enc(id)}/report?format=html`),
  evidence: (id) => api(`/api/runs/${enc(id)}/evidence?format=html`),
  engines: () => api("/api/engines"),
  models: (provider) => api(`/api/engines/providers/${enc(provider)}/models`),
  presets: () => api("/api/config/presets"),
  recipes: () => api("/api/recipes"),
  recipe: (choice) => api(`/api/recipes/config?${new URLSearchParams(Object.entries(choice).filter(([, v]) => v))}`),
  runConfig: (id) => api(`/api/runs/${enc(id)}/config`),
};
export const post = {
  start: (body) => api("/api/runs", { method: "POST", body }),
  plan: (id, body) => api(`/api/runs/${enc(id)}/plan`, { method: "POST", body }),
  report: (id, body) => api(`/api/runs/${enc(id)}/report`, { method: "POST", body }),
  cancel: (id) => api(`/api/runs/${enc(id)}/cancel`, { method: "POST" }),
  send: (id, what) => api(`/api/runs/${enc(id)}/send`, { method: "POST", body: { what } }),
};
/** The sources of a run that waits at an approval step (webapp/sources_api.py). */
export const sources = {
  list: (id) => api(`/api/runs/${enc(id)}/sources`),
  choose: (id, leftOut) => api(`/api/runs/${enc(id)}/sources`, { method: "PUT", body: { left_out: leftOut }, keepalive: true }),
  add: (id, items) => api(`/api/runs/${enc(id)}/sources`, { method: "POST", body: { items } }),
  act: (id, source, action) => api(`/api/runs/${enc(id)}/sources/${enc(source)}`, { method: "POST", body: { action } }),
};
export const putEngines = (body) => api("/api/engines", { method: "PUT", body });
export const continueRun = (id) => api(`/api/runs/${enc(id)}/continue`, { method: "POST" });
/** What a new run starts with, in place of what was kept; {}: Argus's own. */
export const saveDefaults = (body) => api("/api/settings/runs", { method: "PUT", body });
export const saveAppearance = (body) => api("/api/appearance", { method: "PUT", body });
/** The report formats of the user's own (both answer with the whole list, as presets().formats). */
export const ownFormats = {
  keep: (name, format) => api(`/api/formats/${enc(name)}`, { method: "PUT", body: format }),
  remove: (name) => api(`/api/formats/${enc(name)}`, { method: "DELETE" }),
};
export const updates = {
  list: () => api("/api/updates"),
  run: (name) => api(`/api/updates/${enc(name)}`, { method: "POST" }),
};

/** The media library (webapp/media_api.py). */
export const media = {
  list: (params) => api(`/api/media?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null))}`),
  item: (id) => api(`/api/media/${enc(id)}`),
  jobs: () => api("/api/media/jobs"),
  settings: () => api("/api/media/settings"),
  saveSettings: (body) => api("/api/media/settings", { method: "PUT", body }),
  places: () => api("/api/media/places"),
  savePlaces: (site, order) => api("/api/media/places", { method: "PUT", body: { site, order } }),
  swissSync: () => api("/api/media/swiss-sync", { method: "POST" }),
  probe: (url) => api("/api/media/probe", { method: "POST", body: { url } }),
  fetch: (body) => api("/api/media/fetch", { method: "POST", body }),
  convert: (id, quality) => api(`/api/media/${enc(id)}/convert`, { method: "POST", body: { quality } }),
  transcribe: (id, body) => api(`/api/media/${enc(id)}/transcribe`, { method: "POST", body }),
  suggest: (id) => api(`/api/media/${enc(id)}/tag`, { method: "POST" }),
  tagUntagged: () => api("/api/media/tag-untagged", { method: "POST" }),
  saveTags: (id, tags, group) => api(`/api/media/${enc(id)}/tags`, { method: "PUT", body: { tags, group } }),
  rename: (id, title) => api(`/api/media/${enc(id)}/title`, { method: "PUT", body: { title } }),
  send: (id) => api(`/api/media/${enc(id)}/send`, { method: "POST" }),
  attach: (id, runId) => api(`/api/media/${enc(id)}/attach`, { method: "POST", body: { run_id: runId } }),
  remove: (id) => api(`/api/media/${enc(id)}`, { method: "DELETE" }),
  uploadOpen: (name, size) => api("/api/media/uploads", { method: "POST", body: { name, size } }),
  uploadChunk: (uid, offset, blob) => api(`/api/media/uploads/${enc(uid)}?offset=${offset}`, { method: "PUT", raw: blob }),
  uploadFinish: (uid, body) => api(`/api/media/uploads/${enc(uid)}/finish`, { method: "POST", body }),
  uploadCancel: (uid) => api(`/api/media/uploads/${enc(uid)}`, { method: "DELETE" }),
  investigate: (id) => api(`/api/media/${enc(id)}/investigate`, { method: "POST" }),
  saveRepos: (id, repos, bookmark = []) => api(`/api/media/${enc(id)}/repos`, { method: "PUT", body: { repos, bookmark } }),
  bookmark: (id, key) => api(`/api/media/${enc(id)}/bookmark`, { method: "POST", body: { key } }),
};

/** Repo / tool bookmarks (Investigate). */
export const bookmarks = {
  list: (params = {}) => api(`/api/bookmarks?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null))}`),
  note: (id, note) => api(`/api/bookmarks/${enc(id)}`, { method: "PUT", body: { note } }),
  about: (id) => api(`/api/bookmarks/${enc(id)}/about`, { method: "POST" }),
  remove: (id) => api(`/api/bookmarks/${enc(id)}`, { method: "DELETE" }),
};
