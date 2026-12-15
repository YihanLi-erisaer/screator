import { generateKeyPairSync } from "node:crypto";
import { parseArgs } from "node:util";
import { issue, openDatabase, revoke } from "./functions/license/store.mjs";
import { uuidPattern } from "./functions/license/index.mjs";

function days(value, label, max) {
  if (!/^[1-9][0-9]{0,3}$/.test(value) || Number(value) > max) throw new Error(`Invalid ${label}`);
  return Number(value);
}

async function main() {
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: {
      reference: { type: "string" },
      "redeem-days": { type: "string", default: "30" },
      "duration-days": { type: "string", default: "365" },
    },
  });
  const [command, id] = positionals;
  if (command === "keygen" && positionals.length === 1) {
    const { privateKey, publicKey } = generateKeyPairSync("ed25519");
    console.log(JSON.stringify({
      SCREATOR_LICENSE_PRIVATE_KEY: privateKey.export({ format: "der", type: "pkcs8" }).toString("base64url"),
      SCREATOR_LICENSE_PUBLIC_KEY: publicKey.export({ format: "jwk" }).x,
    }, null, 2));
    return;
  }
  const reference = values.reference?.trim();
  if (!(command === "issue" && positionals.length === 1 && reference && reference.length <= 200)
      && !(command === "revoke" && positionals.length === 2 && uuidPattern.test(id))) {
    throw new Error("Usage: admin.mjs keygen | issue --reference ORDER [--redeem-days 30] [--duration-days 365] | revoke LICENSE_ID");
  }
  const db = openDatabase();
  try {
    if (command === "issue") {
      const result = await issue(db, reference, days(values["redeem-days"], "redeem-days", 365),
        days(values["duration-days"], "duration-days", 3650));
      console.log(JSON.stringify(result));
    } else {
      if (!(await revoke(db, id)).rowCount) throw new Error("License not found");
      console.log(JSON.stringify({ id, revoked: true }));
    }
  } finally {
    await db.end();
  }
}

main().catch((error) => {
  const message = error.code === "23505" ? "A code already exists for this reference. Check the original record before issuing a replacement."
    : error.code ? `License database operation failed (${error.code})` : error.message;
  console.error(message);
  process.exitCode = 1;
});
