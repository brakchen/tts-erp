import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const VERSION = "3.3.3";
const SHA256 = "7e70323ba7f259649dd4acce97ac4fefbae8102b2c6d91e2e7be613fd5354be0";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const target = resolve(root, "assets", `scrcpy-server-v${VERSION}`);
const url = `https://github.com/Genymobile/scrcpy/releases/download/v${VERSION}/scrcpy-server-v${VERSION}`;

try {
  const existing = await readFile(target);
  if (createHash("sha256").update(existing).digest("hex") === SHA256) {
    console.log(`already present: ${target} (${existing.length} bytes)`);
    process.exit(0);
  }
} catch {
  // Missing or unreadable: download below.
}

const response = await fetch(url, { redirect: "follow" });
if (!response.ok) {
  throw new Error(`download failed: HTTP ${response.status} ${url}`);
}
const data = new Uint8Array(await response.arrayBuffer());
const digest = createHash("sha256").update(data).digest("hex");
if (digest !== SHA256) {
  throw new Error(`checksum mismatch: expected ${SHA256}, got ${digest}`);
}

await mkdir(dirname(target), { recursive: true });
await writeFile(target, data);
console.log(`wrote ${target} (${data.length} bytes)`);
