import { createHash, randomBytes, randomUUID } from "node:crypto";
import pg from "pg";

const alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
const table = "screator_license.codes";

export function digest(value) {
  return createHash("sha256").update(value, "ascii").digest("hex");
}

export function openDatabase(env = process.env) {
  const environment = env.TCB_ENV || env.CLOUDBASE_ENV_ID;
  if (environment || env.CLOUDBASE_APIKEY) {
    if (!/^[a-z0-9][a-z0-9-]{0,62}$/.test(environment || "") || !env.CLOUDBASE_APIKEY) {
      throw new Error("CloudBase environment ID and API key are required");
    }
    return {
      async query(sql, parameters) {
        const response = await fetch(`https://${environment}.api.tcloudbasegateway.com/v1/rdb/exec-pgsql`, {
          method: "POST",
          headers: { Authorization: `Bearer ${env.CLOUDBASE_APIKEY}`, "Content-Type": "application/json" },
          body: JSON.stringify({ sql, parameters }),
          redirect: "error", signal: AbortSignal.timeout(5000),
        });
        const rows = await response.json();
        if (!response.ok || !Array.isArray(rows)) {
          const error = new Error("CloudBase PostgreSQL request failed");
          error.code = rows.code === "DATABASE_23505" ? "23505" : `CLOUDBASE_${response.status}`;
          throw error;
        }
        return { rows, rowCount: rows.length };
      },
      async end() {},
    };
  }
  if (!env.SCREATOR_LICENSE_DATABASE_URL) {
    throw new Error("SCREATOR_LICENSE_DATABASE_URL is required");
  }
  if (env.SCREATOR_LICENSE_DATABASE_CA && !env.SCREATOR_LICENSE_DATABASE_CA.includes("BEGIN CERTIFICATE")) {
    throw new Error("Invalid database CA");
  }
  const url = new URL(env.SCREATOR_LICENSE_DATABASE_URL);
  // Configure TLS separately so connection-string query options cannot override it.
  if (url.search) throw new Error("Database connection URL must omit query options");
  const ssl = env.SCREATOR_LICENSE_DB_LOCAL === "1" && ["127.0.0.1", "::1", "[::1]", "localhost"].includes(url.hostname)
    ? false
    : { ca: env.SCREATOR_LICENSE_DATABASE_CA, rejectUnauthorized: true };
  return new pg.Pool({
    connectionString: url.toString(), ssl, max: 3,
    idleTimeoutMillis: 15000, connectionTimeoutMillis: 3000, query_timeout: 5000,
  });
}

export async function issue(db, reference, redeemDays, durationDays) {
  const code = Array.from(randomBytes(20), (byte) => alphabet[byte & 31]).join("");
  const id = randomUUID();
  await db.query(`INSERT INTO ${table} (id, code_hash, reference, redeem_before, duration_days)
    VALUES ($1, $2, $3, clock_timestamp() + $4 * interval '1 day', $5)`,
    [id, digest(code), reference, redeemDays, durationDays]);
  return { id, code: "SC-" + code.match(/.{4}/g).join("-") };
}

export function revoke(db, id) {
  return db.query(`UPDATE ${table} SET revoked_at = COALESCE(revoked_at, clock_timestamp()) WHERE id = $1 RETURNING id`, [id]);
}

export async function redeem(db, code, deviceHash) {
  const hash = digest(code);
  // UPDATE locks the matching row and rechecks its predicate after any concurrent update.
  const bound = await db.query(`UPDATE ${table}
    SET device_hash = $2, expires_at = clock_timestamp() + duration_days * interval '1 day'
    WHERE code_hash = $1 AND device_hash IS NULL AND revoked_at IS NULL AND redeem_before > clock_timestamp()
    RETURNING id, EXTRACT(EPOCH FROM expires_at)::double precision AS expires_at`, [hash, deviceHash]);
  if (bound.rowCount) return bound.rows[0];
  const result = await db.query(`SELECT id, device_hash,
    EXTRACT(EPOCH FROM expires_at)::double precision AS expires_at, revoked_at FROM ${table} WHERE code_hash = $1`, [hash]);
  const row = result.rows[0];
  if (!row || !row.device_hash) return "invalid_code";
  if (row.device_hash !== deviceHash) return "already_activated";
  return current(row);
}

export async function refresh(db, id, deviceHash) {
  const result = await db.query(`SELECT id, EXTRACT(EPOCH FROM expires_at)::double precision AS expires_at, revoked_at
    FROM ${table} WHERE id = $1 AND device_hash = $2`, [id, deviceHash]);
  return result.rows[0] ? current(result.rows[0]) : "invalid_device";
}

function current(row) {
  if (row.revoked_at) return "revoked";
  if (row.expires_at <= Date.now() / 1000) return "expired";
  return row;
}
