// The producer still validates the weather data. This check independently
// reads the public rendition and checks bytes against its published inventory.
const JST = 9 * 3600_000;
const KIB = 1024;
const DAY = ms => new Date(ms + JST).toISOString().slice(0, 10);
const decoder = new TextDecoder("utf-8", { fatal: true });
const encoder = new TextEncoder();
const knownAnalytics = "<script type=\"module\" src=\"https://static.cloudflareinsights.com/beacon.min.js/vce701823e78c4301a35b7e07294d87301792088814092\" integrity=\"sha512-UKNk8GbxkABxKcXYuLkO16EleLGUkcvJWtpSNmExE0Too3ZaFAxTscNWEc1OdAv5/BikHawapSCaiD2XCmp+Bw==\" data-cf-beacon='{\"version\":\"2024.11.0\",\"token\":\"95f71c67cb5a41d3ab040fe18f7bcaa4\",\"r\":1,\"spa\":2}' crossorigin=\"anonymous\"></script>\n";
const htmlEnd = "</body>\n</html>\n";
const SHA = /^[a-f0-9]{64}$/;
const ASSETS = {
  png: [12 * 1024 * KIB, "image/png"],
  pdf: [4 * 1024 * KIB, "application/pdf"],
  weather_json: [4 * 1024 * KIB, "application/json"],
};
const FRONTEND = {"index.html":"text/html","app.js":"application/javascript",
  "style.css":"text/css","config.json":"application/json","bootstrap/manifest.json":"application/json"};

export class DeadlineFault extends Error {}
function need(condition, reason) { if (!condition) throw new DeadlineFault(reason); }
function json(bytes) {
  try { return JSON.parse(decoder.decode(bytes)); }
  catch { throw new DeadlineFault("INVALID_DEADLINE_JSON"); }
}
async function sha(bytes) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(digest, value => value.toString(16).padStart(2, "0")).join("");
}

export function deadlineTarget(scheduled) {
  if (!Number.isSafeInteger(scheduled) || scheduled <= 0) return null;
  const local = new Date(scheduled + JST);
  const hour = local.getUTCHours();
  if (local.getUTCMinutes() !== 0 || (hour !== 5 && hour !== 10)) return null;
  const target_date = DAY(scheduled);
  const slot = hour === 5 ? "0900" : "1400";
  return {target_date, slot, deadline: Date.parse(target_date + (hour === 5 ? "T05" : "T10") + ":00:00+09:00")};
}

async function bytes(fetcher, url, limit, media, reason) {
  const response = await fetcher(url, {redirect:"manual", cache:"no-store", headers:{"Cache-Control":"no-cache", "Accept-Encoding":"identity"}, signal:AbortSignal.timeout(8000)});
  const kind = response.headers.get("content-type")?.split(";")[0].toLowerCase();
  const mediaOK = kind === media || (media === "application/javascript" && kind === "text/javascript");
  if (response.status !== 200 || !response.body || !mediaOK ||
      Number(response.headers.get("content-length")) > limit) {
    await response.body?.cancel();
    throw new DeadlineFault(reason);
  }
  const reader = response.body.getReader();
  const chunks = [];
  let count = 0;
  for (;;) {
    const {done,value} = await reader.read();
    if (done) break;
    count += value.length;
    if (count > limit) {
      await reader.cancel();
      throw new DeadlineFault(reason);
    }
    chunks.push(value);
  }
  need(count > 0, reason);
  if (chunks.length === 1) return chunks[0];
  const data = new Uint8Array(count);
  let offset = 0;
  for (const chunk of chunks) { data.set(chunk, offset); offset += chunk.length; }
  return data;
}

function descriptor(record, path, maximum, media) {
  need(record?.path === path && record.media_type === media &&
    Number.isSafeInteger(record.bytes) && record.bytes > 0 && record.bytes <= maximum &&
    SHA.test(record.sha256), "INVALID_DEADLINE_INVENTORY");
  return record;
}

export async function verifyDeadline(target, origin, { fetcher = fetch, now = Date.now, hasReceipt }) {
  need(now() >= target.deadline && DAY(now()) === target.target_date, "EXPIRED_DEADLINE_OCCURRENCE");
  const {target_date,slot} = target;
  const read = (path, limit, media, reason) => bytes(fetcher, new URL(path === "index.html" ? "" : path, origin + "/"), limit, media, reason);
  async function checked(record) {
    const data = await read(record.path, record.bytes, record.media_type, "PUBLIC_ASSET_UNAVAILABLE");
    need(data.length === record.bytes && await sha(data) === record.sha256, "PUBLIC_ASSET_MISMATCH");
    return data;
  }
  const statusBody = await read("status.json", 32*KIB, "application/json", "STATUS_UNAVAILABLE");
  const status = json(statusBody);
  const item = status?.slots?.[slot];
  need(status?.schema === "kyushu-pages-status-1", "INVALID_DEADLINE_STATUS");
  need(item?.valid_date === target_date, "EDITION_NOT_PUBLISHED");
  const release = item.release_id;
  need(/^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$/.test(release) &&
      ["complete","partial"].includes(item.quality) && ["MSM","GSM"].includes(item.model),
      "INVALID_DEADLINE_STATUS");
  const pointer = json(await checked(descriptor(item.pointer, "latest/"+slot+".json", 256*KIB, "application/json")));
  need(pointer?.schema === "kyushu-daily-pointer-1" && pointer.slot === slot &&
    pointer.valid_date === target_date && pointer.release_id === release && pointer.model === item.model &&
    pointer.quality === item.quality && pointer.initial_time_jst === item.initial_time_jst &&
    pointer.weather_generated_time_jst === item.generated_at_jst &&
    pointer.image_generated_time_jst === item.image_generated_at_jst &&
    Date.parse(pointer.publication_deadline_jst) === target.deadline,
    "PUBLIC_POINTER_MISMATCH");
  const prefix = ["releases",target_date,slot,release].join("/") + "/";
  const manifestPath = prefix + "manifest.json";
  const manifest = json(await checked(descriptor(pointer.manifest, manifestPath, 512*KIB, "application/json")));
  need(manifest?.schema === "kyushu-daily-publication-1" && manifest.release_id === release &&
    manifest.target_date === target_date && manifest.forecasts?.length === 1 &&
    manifest.forecasts[0].slot === slot && pointer.manifest_url === "/" + manifestPath &&
    Object.keys(pointer.files ?? {}).length === 3 &&
    Object.keys(manifest.published_files ?? {}).length === 3, "PUBLIC_MANIFEST_MISMATCH");
  for (const [kind,[maximum,media]] of Object.entries(ASSETS)) {
    const file = pointer.files[kind];
    const name = file?.path?.startsWith(prefix) && file.path.slice(prefix.length);
    need(name && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,179}$/.test(name) && name !== "manifest.json" &&
      file.url === "/" + file.path && file.download_url === file.url, "INVALID_DEADLINE_INVENTORY");
    const published = manifest.published_files[kind];
    need(["path","bytes","media_type","sha256","url","download_url"].every(key => published?.[key] === file[key]),
      "PUBLIC_MANIFEST_MISMATCH");
    await checked(descriptor(file, prefix+name, maximum, media));
  }
  for (const [path,media] of Object.entries(FRONTEND)) {
    const data = await read(path, 1024*KIB, media, "PUBLIC_VIEWER_UNAVAILABLE");
    const expected = status.frontend_sha256?.[path];
    need(SHA.test(expected), "INVALID_DEADLINE_INVENTORY");
    if (await sha(data) === expected) continue;
    // Pages can inject its analytics script before the closing tags. Only
    // accept the result if removing that single suffix restores the pinned hash.
    const html = path === "index.html" ? decoder.decode(data) : "";
    const suffix = knownAnalytics + htmlEnd;
    const first = html.indexOf(knownAnalytics);
    const clean = html.endsWith(suffix) && first === html.length - suffix.length ?
      html.slice(0, first) + htmlEnd : html;
    need(clean !== html && await sha(encoder.encode(clean)) === expected, "PUBLIC_VIEWER_MISMATCH");
  }
  const final = await read("status.json", 32*KIB, "application/json", "STATUS_UNAVAILABLE");
  need(await sha(final) === await sha(statusBody), "PUBLIC_DEPLOYMENT_CHANGED");
  need(DAY(now()) === target_date, "EXPIRED_DEADLINE_OCCURRENCE");
  const name = "public-readback-" + target_date + "-" + slot + "-" + (await sha(encoder.encode(origin))).slice(0,16);
  need(await hasReceipt(name), "ON_TIME_RECEIPT_UNCONFIRMED");
  return {status:"DELIVERED_BY_DEADLINE",target_date,slot,release_id:release};
}
