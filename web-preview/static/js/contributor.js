/** Persistent anonymous contributor identity for physical-rock strikes. */

export const CONTRIBUTOR_STORAGE_KEY = "dent.contributor_id";

const UUID_V4_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

export function uuid4() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function isUuidV4(value) {
  return typeof value === "string" && UUID_V4_RE.test(value.toLowerCase());
}

/** Create once in localStorage, then reuse the same UUID v4 on every strike. */
export function contributorId() {
  try {
    const stored = (localStorage.getItem(CONTRIBUTOR_STORAGE_KEY) || "").trim().toLowerCase();
    if (isUuidV4(stored)) return stored;
    const created = uuid4().toLowerCase();
    localStorage.setItem(CONTRIBUTOR_STORAGE_KEY, created);
    return created;
  } catch {
    if (!contributorId._memory) contributorId._memory = uuid4().toLowerCase();
    return contributorId._memory;
  }
}
