// GPV and rendering stay in Actions.
import {DeadlineFault, deadlineTarget, verifyDeadline} from "./deadline.mjs";
export const WORKFLOW = "weather-daily.yml";
export const API_VERSION = "2026-03-10";
export const STATUS_LIMIT = 4096;
export const AIRPORT_CRON = "0,20,40 * * * *";
export const HISTORY_LIMIT = 30;
export const HISTORY_PAGES = 10;
// Thirty GitHub run records measured about 380 KiB; keep the history read bounded.
export const HISTORY_BYTES = 512 * 1024;
const SKEW_MS = 60_000;
const JST = 9 * 3600_000;
const ACTIVE = ["queued", "in_progress", "waiting", "pending", "requested"];
const WORKER_TICKS = {
  "0900": new Set(Array.from({ length: 19 }, (_, i) => tickClock(15 + i * 20))),
  "1400": new Set(Array.from({ length: 15 }, (_, i) => tickClock(375 + i * 20))),
};
// Read-only compatibility for same-day history from before the schedule switch.
const LEGACY_TICKS = {
  "0900": new Set(["0420", "0440", "0500", "0520", "0540", "0600", "0620"]),
  "1400": new Set(["0920", "0940", "1000", "1020", "1040", "1100"]),
};
function tickClock(minutes) {
  return `${String(Math.floor(minutes / 60)).padStart(2, "0")}${String(minutes % 60).padStart(2, "0")}`;
}
const decoder = new TextDecoder("utf-8", { fatal: true });
const noDiagnostics = () => {};

export class Fault extends Error {}
function requireThat(value, code) { if (!value) throw new Fault(code); }
function plain(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }
const jstDate = (instant) => new Date(instant + JST).toISOString().slice(0, 10);

function isoDay(day) {
  requireThat(typeof day === "string" && /^\d{4}-\d{2}-\d{2}$/.test(day), "INVALID_DATE");
  const instant = Date.parse(`${day}T00:00:00+09:00`);
  requireThat(Number.isFinite(instant) && jstDate(instant) === day, "INVALID_DATE");
  return instant;
}

function jstTimestamp(value) {
  requireThat(typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+09:00$/.test(value), "INVALID_TIMESTAMP");
  const day = value.slice(0, 10);
  isoDay(day);
  const instant = Date.parse(value);
  requireThat(Number.isFinite(instant), "INVALID_TIMESTAMP");
  const normalized = new Date(instant + JST).toISOString();
  requireThat(normalized.slice(0, 19) === value.slice(0, 19), "INVALID_TIMESTAMP");
  return instant;
}

function utcTimestamp(value) {
  requireThat(typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$/.test(value), "UNKNOWN_ACTIONS");
  const instant = Date.parse(value);
  requireThat(Number.isFinite(instant) && new Date(instant).toISOString().slice(0, 19) === value.slice(0, 19), "UNKNOWN_ACTIONS");
  return instant;
}

function configuration(env) {
  requireThat(env.MODE === "observe" || env.MODE === "dispatch", "INVALID_MODE");
  requireThat(typeof env.GITHUB_REPOSITORY === "string" &&
    /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(env.GITHUB_REPOSITORY) &&
    env.GITHUB_REPOSITORY !== "OWNER/REPOSITORY", "INVALID_REPOSITORY");
  requireThat(typeof env.GITHUB_BRANCH === "string" && /^[A-Za-z0-9_./-]{1,120}$/.test(env.GITHUB_BRANCH) &&
    !env.GITHUB_BRANCH.includes(".."), "INVALID_BRANCH");
  let statusURL;
  try { statusURL = new URL(env.STATUS_URL); } catch { throw new Fault("INVALID_STATUS_URL"); }
  requireThat(statusURL.protocol === "https:" && statusURL.pathname === "/status.json" &&
    !statusURL.username && !statusURL.password && !statusURL.search && !statusURL.hash &&
    !statusURL.hostname.endsWith(".invalid"), "INVALID_STATUS_URL");
  return { statusURL: statusURL.href, repository: env.GITHUB_REPOSITORY,
    api: `https://api.github.com/repos/${env.GITHUB_REPOSITORY}/actions/workflows/${WORKFLOW}` };
}

/** Derive the requested JST date/slot from the occurrence, never from late delivery. */
export function occurrence(scheduledTime, now) {
  requireThat(Number.isSafeInteger(scheduledTime) && scheduledTime > 0 &&
    Number.isFinite(now), "INVALID_OCCURRENCE");
  const local = new Date(scheduledTime + JST);
  const hour = local.getUTCHours(), minute = local.getUTCMinutes();
  // Cloudflare scheduledTime may include seconds/milliseconds (e.g. 04:20:07.197).
  // Use the scheduled minute, while retaining the original JST date.
  const hhmm = `${String(hour).padStart(2, "0")}${String(minute).padStart(2, "0")}`;
  const slots = ["0900", "1400"].filter(slot => WORKER_TICKS[slot].has(hhmm));
  requireThat(slots.length > 0, "INVALID_OCCURRENCE");
  const targetDate = jstDate(scheduledTime);
  requireThat(jstDate(now) === targetDate, "EXPIRED_DAY");
  requireThat(scheduledTime <= now, "FUTURE_OCCURRENCE");
  return slots.map(slot => ({ targetDate, slot, scheduledTime,
    requestId: `worker-${targetDate.replaceAll("-", "")}-${slot}-${hhmm}` }));
}

/** One request, bounded body/time, no redirect, no automatic POST retry. */
async function request(stage, url, fetcher, diagnose, options = {}, limit = STATUS_LIMIT) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8_000);
  let status = "IO_ERROR", size = 0;
  try {
    const response = await fetcher(url, { ...options, redirect: "manual", signal: controller.signal });
    status = response.status;
    if (response.status !== 200) {
      await response.body?.cancel();
      throw new Fault(`${stage.toUpperCase()}_HTTP_${response.status}`);
    }
    const contentType = response.headers.get("content-type") || "";
    requireThat(/^application\/(?:[a-z0-9.+-]+\+)?json(?:\s*;|$)/i.test(contentType), "NON_JSON_RESPONSE");
    const declared = Number(response.headers.get("content-length"));
    requireThat(!Number.isFinite(declared) || declared <= limit, "BODY_LIMIT");
    const reader = response.body?.getReader();
    const chunks = [];
    if (reader) for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.length;
      if (size > limit) {
        status = "BODY_LIMIT";
        await reader.cancel();
        throw new Fault("BODY_LIMIT");
      }
      chunks.push(value);
    }
    const bytes = chunks.length === 1 ? chunks[0] : new Uint8Array(size);
    if (chunks.length > 1) {
      let offset = 0;
      for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
    }
    let value;
    try { value = JSON.parse(decoder.decode(bytes)); }
    catch { throw new Fault("INVALID_JSON"); }
    return { value, response };
  } finally {
    clearTimeout(timeout);
    // Code-owned stage/status/size only: no bodies, headers, token, or secret URL.
    diagnose({ stage, status, bytes: size });
  }
}

/** This tiny file is a scheduling hint, not an independent verification of PNG/PDF. */
function statusHint(value, now) {
  requireThat(plain(value) && value.schema === "kyushu-pages-status-1" && plain(value.slots), "INVALID_STATUS");
  for (const slot of ["0900", "1400"]) {
    requireThat(Object.hasOwn(value.slots, slot), "INVALID_STATUS");
    const item = value.slots[slot];
    if (item === null) continue;
    requireThat(plain(item) && (item.quality === "complete" || item.quality === "partial") &&
      (item.model === "MSM" || item.model === "GSM") && typeof item.release_id === "string" &&
      /^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$/.test(item.release_id), "INVALID_STATUS");
    isoDay(item.valid_date);
    const initial = jstTimestamp(item.initial_time_jst);
    const generated = jstTimestamp(item.generated_at_jst);
    requireThat(jstDate(generated) === item.valid_date && initial <= generated && generated <= now + SKEW_MS,
      "INVALID_STATUS_TIMES");
  }
  return value.slots;
}

function isReady(item, target, now) {
  const midnight = isoDay(target.targetDate);
  const firstHour = target.slot === "0900" ? 0 : 6;
  const secondStage = midnight + ((firstHour + 3) * 60 + 15) * 60_000;
  const initialAfter = midnight + (firstHour + (now >= secondStage ? 3 : 0)) * 3600_000;
  return Boolean(item && item.valid_date === target.targetDate && item.quality === "complete" &&
    item.model === "MSM" && jstTimestamp(item.initial_time_jst) >= initialAfter &&
    jstTimestamp(item.generated_at_jst) <= now + SKEW_MS);
}

function listShape(value) {
  requireThat(plain(value) && Number.isSafeInteger(value.total_count) && value.total_count >= 0 &&
    Array.isArray(value.workflow_runs), "UNKNOWN_ACTIONS");
}

// Only read failures are retryable. Validation failures and POSTs never enter here.
async function historyRequest(stage, url, fetcher, diagnose, headers, limit, sleep) {
  for (let attempt = 0; ; attempt++) {
    try {
      return await request(stage, url, fetcher, diagnose, { headers }, limit);
    } catch (error) {
      const transient = !(error instanceof Fault) || /_HTTP_(408|429|5\d\d)$/.test(error.message);
      if (!transient || attempt === 2) throw error;
      await sleep(attempt === 0 ? 1_000 : 3_000);
    }
  }
}

async function recentHistory(config, target, fetcher, diagnose, headers, sleep) {
  const runs = [];
  let total;
  for (let page = 1; page <= HISTORY_PAGES; page++) {
    const query = new URLSearchParams({ event: "workflow_dispatch", per_page: String(HISTORY_LIMIT),
      created: ">=" + new Date(isoDay(target.targetDate)).toISOString(), page: String(page) });
    const { value, response } = await historyRequest("github_recent", `${config.api}/runs?${query}`,
      fetcher, diagnose, headers, HISTORY_BYTES, sleep);
    listShape(value);
    total ??= value.total_count;
    requireThat(total === value.total_count && total <= HISTORY_LIMIT * HISTORY_PAGES &&
      value.workflow_runs.length === Math.min(HISTORY_LIMIT, total - runs.length), "TRUNCATED_ACTIONS");
    runs.push(...value.workflow_runs);
    const more = runs.length < total;
    requireThat(/rel="next"/.test(response.headers.get("link") || "") === more, "TRUNCATED_ACTIONS");
    if (!more) return runs;
  }
  throw new Fault("TRUNCATED_ACTIONS");
}

function workerIdentity(title) {
  if (!title.startsWith("weather-worker/")) return null;
  const match = /^weather-worker\/(\d{4}-\d{2}-\d{2})\/(0900|1400)\/(worker-\d{8}-(?:0900|1400)-\d{4})$/.exec(title);
  requireThat(match, "UNKNOWN_WORKER_HISTORY");
  const [, day, slot, requestId] = match;
  isoDay(day);
  const hhmm = requestId.slice(-4);
  requireThat(requestId === `worker-${day.replaceAll("-", "")}-${slot}-${hhmm}` &&
    (WORKER_TICKS[slot].has(hhmm) || LEGACY_TICKS[slot].has(hhmm)), "UNKNOWN_WORKER_HISTORY");
  return { day, slot, requestId };
}

function checkRecent(runs, target, now) {
  const ids = new Set(), workers = [];
  for (const run of runs) {
    requireThat(plain(run) && Number.isSafeInteger(run.id) && run.id > 0 && !ids.has(run.id) &&
      typeof run.display_title === "string" && ["completed", ...ACTIVE].includes(run.status), "UNKNOWN_ACTIONS");
    ids.add(run.id);
    const created = utcTimestamp(run.created_at);
    requireThat(created >= isoDay(target.targetDate) && created <= now + SKEW_MS, "UNKNOWN_ACTIONS");
    if (run.status !== "completed") return "IN_FLIGHT";
    const identity = workerIdentity(run.display_title);
    if (identity?.day === target.targetDate && identity.slot === target.slot) workers.push({ ...identity, created });
  }
  if (workers.some(run => run.requestId === target.requestId)) return "DUPLICATE_REQUEST";
  return null;
}

function dispatchReceipt(value, repository) {
  requireThat(plain(value) && Number.isSafeInteger(value.workflow_run_id) && value.workflow_run_id > 0,
    "DISPATCH_UNCONFIRMED");
  const apiURL = `https://api.github.com/repos/${repository}/actions/runs/${value.workflow_run_id}`;
  const htmlURL = `https://github.com/${repository}/actions/runs/${value.workflow_run_id}`;
  requireThat(typeof value.run_url === "string" && value.run_url.toLowerCase() === apiURL.toLowerCase() &&
    typeof value.html_url === "string" && value.html_url.toLowerCase() === htmlURL.toLowerCase(), "DISPATCH_UNCONFIRMED");
  return { workflow_run_id: value.workflow_run_id, run_url: value.run_url, html_url: value.html_url };
}

/** Scheduled-only decision. History is an admission hint; Actions owns final dedup/publication. */
export async function tick(env, scheduledTime, { fetcher = fetch, now = Date.now, diagnose = noDiagnostics,
  sleep = ms => new Promise(resolve => setTimeout(resolve, ms)) } = {}) {
  const config = configuration(env);
  const targets = occurrence(scheduledTime, now());
  let ignoredStaleRun;
  const result = (target, status) => ({ status, publication: "NOT_VERIFIED", target_date: target.targetDate,
    slot: target.slot, request_id: target.requestId,
    ...(ignoredStaleRun ? { ignored_stale_run: ignoredStaleRun } : {}) });
  const results = [];
  const finish = () => targets.length === 1 ? results[0] : {
    status: results.some(item => item.status === "UNKNOWN") ? "UNKNOWN" : "CHECKED_SLOTS",
    publication: "NOT_VERIFIED", results,
  };
  const status = await request("status", config.statusURL, fetcher, diagnose, { cache: "no-store" });
  const slots = statusHint(status.value, now());
  const needed = targets.filter(target => {
    if (!isReady(slots[target.slot], target, now())) return true;
    results.push(result(target, "READY_MSM"));
    return false;
  });
  if (!needed.length) return finish();
  requireThat(typeof env.GITHUB_TOKEN === "string" && env.GITHUB_TOKEN.length > 0, "AUTH_REQUIRED");
  const headers = { Accept: "application/vnd.github+json", "User-Agent": "Kyushu-weather-trigger",
    "X-GitHub-Api-Version": API_VERSION, Authorization: `Bearer ${env.GITHUB_TOKEN}` };
  // An unbounded-age active query catches old approvals too. One row proves busy;
  // do not download all historical active runs merely to decide not to dispatch.
  for (const active of ACTIVE) {
    const query = new URLSearchParams({ status: active, per_page: "1" });
    const response = await historyRequest(`github_${active}`, `${config.api}/runs?${query}`, fetcher, diagnose,
      headers, 64 * 1024, sleep);
    const value = response.value;
    requireThat(plain(value) && Number.isSafeInteger(value.total_count) && value.total_count >= 0 &&
      Array.isArray(value.workflow_runs), "UNKNOWN_ACTIONS");
    if (value.total_count > 0) {
      const run = value.workflow_runs[0];
      // Only bypass a single, verified prior-day entry on its first attempt.
      // Do not ignore other queued entries or cancel any workflow runs.
      if (active === "queued" && value.total_count === 1 && value.workflow_runs.length === 1 &&
          !/rel="next"/.test(response.response.headers.get("link") || "") && plain(run) &&
          run.status === "queued" && run.run_attempt === 1 && Number.isSafeInteger(run.id) && run.id > 0 &&
          typeof run.created_at === "string" &&
          /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?Z$/.test(run.created_at)) {
        const created = Date.parse(run.created_at);
        if (Number.isFinite(created) && jstDate(created) < targets[0].targetDate) {
          const jobsURL = `https://api.github.com/repos/${config.repository}/actions/runs/${run.id}/jobs?per_page=1`;
          // One attempt leaves room for the two publication requests within the subrequest budget.
          const jobs = await request("github_queued_jobs", jobsURL, fetcher, diagnose, { headers }, 64 * 1024);
          if (plain(jobs.value) && jobs.value.total_count === 0 && Array.isArray(jobs.value.jobs) &&
              jobs.value.jobs.length === 0 && !/rel="next"/.test(jobs.response.headers.get("link") || "")) {
            ignoredStaleRun = { id: run.id, created_at: run.created_at,
              url: `https://github.com/${config.repository}/actions/runs/${run.id}` };
            // Keep the evidence in scheduled()'s final log even if a later step throws.
            diagnose({ stage: "ignored_stale_queue", ...ignoredStaleRun });
            continue;
          }
        }
      }
      results.push(...needed.map(target => result(target, "IN_FLIGHT")));
      return finish();
    }
    requireThat(value.workflow_runs.length === 0 && !/rel="next"/.test(response.response.headers.get("link") || ""),
      "UNKNOWN_ACTIONS");
  }
  const runs = await recentHistory(config, targets[0], fetcher, diagnose, headers, sleep);
  // Validate the shared snapshot for BOTH editions before any POST. The 06:15
  // pair is admitted together; Actions queue:max serializes their publication.
  const decisions = needed.map(target => ({ target, reason: checkRecent(runs, target, now()) }));
  for (const { target, reason } of decisions) {
    if (reason) {
      results.push(result(target, reason));
      continue;
    }
    try {
      // Recheck before EACH POST, including a slow first dispatch crossing midnight.
      occurrence(scheduledTime, now());
      if (env.MODE === "observe") {
        results.push(result(target, "WOULD_DISPATCH"));
        continue;
      }
      const receipt = await request("dispatch", `${config.api}/dispatches`, fetcher, diagnose, {
        method: "POST", headers: { ...headers, "Content-Type": "application/json" },
        body: JSON.stringify({ ref: env.GITHUB_BRANCH, return_run_details: true, inputs: {
          target_date: target.targetDate, slot: target.slot, request_id: target.requestId, trigger: "worker",
          publish: "true", operation: "refresh",
        } }),
      }, 4096);
      results.push({ ...result(target, "DISPATCH_ACCEPTED"), ...dispatchReceipt(receipt.value, config.repository) });
    } catch (error) {
      if (targets.length === 1) throw error;
      // An ambiguous POST is never replayed; still account for the other edition.
      results.push({ ...result(target, "UNKNOWN"),
        reason: error instanceof Fault ? error.message : "IO_OR_VALIDATION_FAILED" });
    }
  }
  return finish();
}

export async function airportTick(env, scheduledTime, { fetcher = fetch, diagnose = noDiagnostics } = {}) {
  if (env.AIRPORT_FORECAST_ENABLED !== "true") return { status: "DISABLED" };
  const config = configuration(env);
  const slot = new Date(Math.floor(scheduledTime / 60000) * 60000);
  requireThat(Number.isFinite(slot.getTime()) && [0, 20, 40].includes(slot.getUTCMinutes()), "INVALID_OCCURRENCE");
  if (env.MODE === "observe") return { status: "WOULD_DISPATCH" };
  requireThat(typeof env.GITHUB_TOKEN === "string" && env.GITHUB_TOKEN, "MISSING_TOKEN");
  const endpoint = config.api.replace(WORKFLOW, "airport-forecast.yml");
  const receipt = await request("airport_dispatch", `${endpoint}/dispatches`, fetcher, diagnose, {
    method: "POST",
    headers: { Authorization: `Bearer ${env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json",
      "User-Agent": "Kyushu-weather-trigger",
      "X-GitHub-Api-Version": API_VERSION, "Content-Type": "application/json" },
    body: JSON.stringify({ ref: env.GITHUB_BRANCH, return_run_details: true,
      inputs: { scheduled_for: slot.toISOString(), request_id: slot.toISOString(), publish: "true" } }),
  });
  return { status: "DISPATCH_ACCEPTED", ...dispatchReceipt(receipt.value, config.repository) };
}

export async function deadlineTick(env, target, {fetcher = fetch, now = Date.now, diagnose = noDiagnostics} = {}) {
  const config = configuration(env);
  const origin = new URL(config.statusURL).origin;
  const root = "https://api.github.com/repos/" + config.repository;
  const hasReceipt = async name => {
    requireThat(typeof env.GITHUB_TOKEN === "string" && env.GITHUB_TOKEN, "MISSING_TOKEN");
    const headers = {Authorization: "Bearer " + env.GITHUB_TOKEN, Accept: "application/vnd.github+json",
      "User-Agent": "Kyushu-weather-trigger", "X-GitHub-Api-Version": API_VERSION};
    const query = new URLSearchParams({name, per_page:"30"});
    const {value} = await request("deadline_receipt", root + "/actions/artifacts?" + query,
      fetcher, diagnose, {headers}, 64 * 1024);
    requireThat(Array.isArray(value.artifacts) && value.total_count === value.artifacts.length, "DEADLINE_HISTORY_UNCONFIRMED");
    for (const artifact of value.artifacts) {
      const run = artifact?.workflow_run;
      if (artifact?.name !== name || artifact.expired !== false || run?.head_branch !== "main" ||
          !Number.isSafeInteger(run.id) || run.id < 1 || !Number.isSafeInteger(run.repository_id) ||
          run.head_repository_id !== run.repository_id) continue;
      const detail = await request("deadline_receipt_run", root + "/actions/runs/" + run.id,
        fetcher, diagnose, {headers}, 64 * 1024);
      if (detail.value.id === run.id && detail.value.path === ".github/workflows/weather-daily.yml" &&
          detail.value.head_branch === "main" && ["schedule","workflow_dispatch"].includes(detail.value.event)) return true;
    }
    return false;
  };
  return verifyDeadline(target, origin, {fetcher, now, hasReceipt});
}

export default {
  // workers.dev/preview URLs are also disabled in configuration. There is no
  // public manual dispatch endpoint, even if a future operator adds a route.
  async fetch() { return new Response("Not found", { status: 404 }); },
  async scheduled(event, env) {
    const diagnostics = [];
    let result, deadlineFailure;
    try {
      const options = { diagnose: record => diagnostics.push(record) };
      if (event.cron === AIRPORT_CRON) {
        const target = deadlineTarget(event.scheduledTime);
        const airport = airportTick(env, event.scheduledTime, options);
        if (target) {
          const [check, request] = await Promise.allSettled([deadlineTick(env, target, options), airport]);
          const failed = outcome => outcome.reason instanceof Fault || outcome.reason instanceof DeadlineFault
            ? outcome.reason.message : "IO_OR_VALIDATION_FAILED";
          const deadline = check.status === "fulfilled" ? check.value :
            {status:"DEADLINE_UNCONFIRMED", target_date:target.target_date, slot:target.slot, reason:failed(check)};
          console.log(JSON.stringify({check:"public_deadline", ...deadline}));
          result = request.status === "fulfilled" ? request.value : {status:"UNKNOWN", reason:failed(request)};
          if (request.status === "rejected") throw request.reason;
          if (check.status === "rejected") deadlineFailure = deadline.reason;
        } else result = await airport;
      } else result = await tick(env, event.scheduledTime, options);
      if (result.status === "UNKNOWN") throw new Fault("SLOT_DISPATCH_UNCONFIRMED");
    } catch (error) {
      result = { ...result, status: "UNKNOWN", publication: "NOT_VERIFIED",
        reason: error instanceof Fault || error instanceof DeadlineFault ? error.message : "IO_OR_VALIDATION_FAILED" };
      throw new Error(`Weather trigger check failed: ${result.reason}`);
    } finally {
      console.log(JSON.stringify({ ...result, diagnostics }));
    }
    // Fail the Cron for an unverified deadline without rewriting an independent dispatch receipt.
    if (deadlineFailure) throw new Error("Weather deadline check failed: " + deadlineFailure);
  },
};
