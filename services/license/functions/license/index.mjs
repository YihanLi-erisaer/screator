import { createPrivateKey, sign } from "node:crypto";
import { createServer } from "node:http";
import { pathToFileURL } from "node:url";
import { digest, openDatabase, redeem, refresh } from "./store.mjs";

const day = 86400;
export const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const codePattern = /^[0-9A-HJKMNP-TV-Z]{20}$/;

function reply(response, status, body) {
  response.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" });
  response.end(JSON.stringify(body));
}

async function parseRequest(request) {
  const chunks = [];
  let length = 0;
  for await (const chunk of request) {
    length += chunk.length;
    if (length > 4096) throw new Error("request too large");
    chunks.push(chunk);
  }
  const value = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("invalid request");
  return value;
}

function licenseToken(key, row, deviceHash) {
  const issuedAt = Math.floor(Date.now() / 1000);
  const entitlementExpiresAt = Math.floor(row.expires_at);
  if (!Number.isSafeInteger(entitlementExpiresAt) || entitlementExpiresAt <= issuedAt) return null;
  const payload = Buffer.from(JSON.stringify({
    v: 1, product: "screator", license_id: row.id, device_id: deviceHash,
    issued_at: issuedAt, refresh_at: Math.min(issuedAt + day, entitlementExpiresAt),
    expires_at: Math.min(issuedAt + 7 * day, entitlementExpiresAt),
    entitlement_expires_at: entitlementExpiresAt,
  })).toString("base64url");
  return `${payload}.${sign(null, Buffer.from(payload, "ascii"), key).toString("base64url")}`;
}

export function createLicenseServer(db, key) {
  if (key.asymmetricKeyType !== "ed25519") throw new Error("Expected Ed25519 signing key");
  return createServer(async (request, response) => {
    // CloudBase may forward either the full gateway path or the function-relative path.
    const endpoint = request.url?.split("?")[0].split("/").at(-1);
    if (request.method !== "POST" || !["activate", "refresh"].includes(endpoint)) {
      return reply(response, 404, { error: "not_found" });
    }
    let params;
    try {
      params = await parseRequest(request);
    } catch {
      return reply(response, 400, { error: "invalid_request" });
    }
    if (typeof params.device_secret !== "string" || !/^[a-f0-9]{64}$/.test(params.device_secret)) {
      return reply(response, 400, { error: "invalid_request" });
    }
    const deviceHash = digest(params.device_secret);
    try {
      let result;
      if (endpoint === "activate") {
        const code = typeof params.code === "string" ? params.code.toUpperCase().replace(/[\s-]/g, "").replace(/^SC(?=.{20}$)/, "") : "";
        if (!codePattern.test(code)) return reply(response, 400, { error: "invalid_code" });
        result = await redeem(db, code, deviceHash);
      } else {
        if (typeof params.license_id !== "string" || !uuidPattern.test(params.license_id)) {
          return reply(response, 400, { error: "invalid_request" });
        }
        result = await refresh(db, params.license_id, deviceHash);
      }
      if (typeof result === "string") return reply(response, 403, { error: result });
      const token = licenseToken(key, result, deviceHash);
      if (!token) return reply(response, 403, { error: "expired" });
      return reply(response, 200, { token });
    } catch (error) {
      console.error("License service request failed", error.code || error.name);
      return reply(response, 503, { error: "unavailable" });
    }
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const key = createPrivateKey({
    key: Buffer.from(process.env.SCREATOR_LICENSE_PRIVATE_KEY || "", "base64url"),
    format: "der", type: "pkcs8",
  });
  const db = openDatabase();
  db.on?.("error", (error) => console.error("License database connection failed", error.code || error.name));
  const host = process.env.SCREATOR_LICENSE_DB_LOCAL === "1" ? "127.0.0.1" : "0.0.0.0";
  createLicenseServer(db, key).listen(Number(process.env.PORT || 9000), host);
}
