/** Public physical-rock Wall. Displays public_id only — never a raw contributor secret. */

const wallSummaryEl = document.getElementById("wallSummary");
const wallUnattributedEl = document.getElementById("wallUnattributed");
const wallListEl = document.getElementById("wallList");
const wallStatusEl = document.getElementById("wallStatus");

const PUBLIC_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;

function setStatus(text) {
  if (wallStatusEl) wallStatusEl.textContent = text || "";
}

function formatWhen(iso) {
  if (!iso || typeof iso !== "string") return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toISOString().replace(".000Z", "Z");
}

function asCount(value) {
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? Math.floor(n) : 0;
}

function renderWall(payload) {
  if (!wallListEl || !wallSummaryEl) return;
  const entries = Array.isArray(payload?.entries) ? payload.entries : [];
  const contributorCount = asCount(payload?.contributor_count);
  const unattributed = asCount(payload?.unattributed_strikes);

  wallSummaryEl.textContent =
    contributorCount === 1
      ? "1 contributor"
      : `${contributorCount.toLocaleString("en-US")} contributors`;

  if (wallUnattributedEl) {
    if (unattributed > 0) {
      const noun = unattributed === 1 ? "dent has" : "dents have";
      wallUnattributedEl.hidden = false;
      wallUnattributedEl.textContent =
        `${unattributed.toLocaleString("en-US")} earlier ${noun} no contributor identity.`;
    } else {
      wallUnattributedEl.hidden = true;
      wallUnattributedEl.textContent = "";
    }
  }

  wallListEl.replaceChildren();
  if (entries.length === 0) {
    const empty = document.createElement("li");
    empty.className = "wall-empty";
    empty.textContent = "No attributed contributions yet.";
    wallListEl.append(empty);
    setStatus("");
    return;
  }

  for (const entry of entries) {
    const publicId = typeof entry?.public_id === "string" ? entry.public_id.trim() : "";
    if (!PUBLIC_ID_RE.test(publicId)) continue;
    const item = document.createElement("li");
    item.className = "wall-entry";

    const idEl = document.createElement("span");
    idEl.className = "wall-id";
    idEl.textContent = publicId;

    const countsEl = document.createElement("span");
    countsEl.className = "wall-counts";
    const strikes = asCount(entry.strike_count);
    const dents = asCount(entry.dent_count);
    const strikeLabel = strikes === 1 ? "strike" : "strikes";
    const dentLabel = dents === 1 ? "dent" : "dents";
    countsEl.textContent = `${strikes.toLocaleString("en-US")} ${strikeLabel} · ${dents.toLocaleString("en-US")} ${dentLabel}`;

    const whenEl = document.createElement("time");
    whenEl.className = "wall-when";
    const when = formatWhen(entry.last_contribution_at);
    if (when) {
      whenEl.dateTime = entry.last_contribution_at;
      whenEl.textContent = when;
    }

    item.append(idEl, countsEl, whenEl);
    wallListEl.append(item);
  }
  setStatus("");
}

export async function refreshWall() {
  if (!wallSummaryEl || !wallListEl) return null;
  try {
    const res = await fetch("/api/staging/wall", { cache: "no-store" });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok || payload?.ok === false) {
      wallSummaryEl.textContent = "Wall is unavailable right now.";
      setStatus("");
      return payload;
    }
    renderWall(payload);
    return payload;
  } catch {
    wallSummaryEl.textContent = "Wall is unavailable right now.";
    setStatus("");
    return null;
  }
}

export function startWallPolling() {
  if (!wallSummaryEl || document.getElementById("wall")?.dataset.geometryOnly === "1") {
    return;
  }
  refreshWall();
  setInterval(() => {
    if (!document.hidden) refreshWall();
  }, 15000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshWall();
  });
}
