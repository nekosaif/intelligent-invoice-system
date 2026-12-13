import { test as setup } from "@playwright/test";
import { spawnSync } from "node:child_process";
import { EMAIL, password, REPO, stackDown } from "./env";

// Creates the e2e reviewer with the docintel CLI in the api container. Nothing else in the stack is changed.
setup("e2e reviewer exists", async ({ request, baseURL }) => {
  const down = await stackDown(request, baseURL);
  setup.skip(down !== null, down ?? "");
  const pw = password();
  const r = spawnSync("docker", ["compose", "exec", "-T", "api", "python", "-m", "docintel.cli", "create-user", "--email", EMAIL, "--role", "reviewer"], {
    cwd: REPO, input: `${pw}\n${pw}\n`, encoding: "utf8", timeout: 60_000,
  });
  const out = `${r.stdout ?? ""}${r.stderr ?? ""}`;
  if (r.status !== 0 && !out.includes("user exists")) throw new Error(`could not create ${EMAIL} (exit ${r.status}): ${out || r.error}`);
});
