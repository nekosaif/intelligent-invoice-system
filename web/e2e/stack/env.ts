import type { APIRequestContext } from "@playwright/test";
import { randomBytes } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";

export const REPO = path.resolve(__dirname, "../../..");
export const EMAIL = process.env.E2E_EMAIL ?? "e2e-reviewer@docintel.test";
export const SYNTH_PDF = process.env.E2E_SYNTH_PDF ?? path.join(REPO, "data/synth/0000/clean.pdf");
const PASSWORD_FILE = path.join(__dirname, "../.auth/stack-password"); // git-ignored

/** E2E_PASSWORD, or a random one made on the first run and kept next to the specs (the user is created with it). */
export function password(): string {
  if (process.env.E2E_PASSWORD) return process.env.E2E_PASSWORD;
  if (!existsSync(PASSWORD_FILE)) {
    mkdirSync(path.dirname(PASSWORD_FILE), { recursive: true });
    writeFileSync(PASSWORD_FILE, randomBytes(18).toString("base64url"), { mode: 0o600 });
  }
  return readFileSync(PASSWORD_FILE, "utf8").trim();
}

/** Null when the stack answers through Caddy, else why the stack specs skip. */
export async function stackDown(request: APIRequestContext, baseURL: string | undefined): Promise<string | null> {
  const why = `stack not reachable at ${baseURL}: start it with \`make up\` (or set BASE_URL), then run \`make e2e-stack\``;
  try {
    const r = await request.get("/login", { timeout: 5_000 });
    return r.ok() ? null : `${why} (GET /login answered ${r.status()})`;
  } catch {
    return why;
  }
}
