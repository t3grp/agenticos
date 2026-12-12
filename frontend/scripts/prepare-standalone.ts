import { access, cp, mkdir, rm } from "node:fs/promises";
import { join } from "node:path";

import { checkHelpArtifact } from "../help-artifact";

await checkHelpArtifact();
const standalone = join(process.cwd(), ".next/standalone");
await access(join(standalone, "server.js"));

// Replace generated output so a removed help page cannot survive a local restart.
await rm(join(standalone, "public"), { recursive: true, force: true });
await cp(join(process.cwd(), "public"), join(standalone, "public"), { recursive: true });
await mkdir(join(standalone, ".next"), { recursive: true });
await rm(join(standalone, ".next/static"), { recursive: true, force: true });
await cp(join(process.cwd(), ".next/static"), join(standalone, ".next/static"), {
  recursive: true,
});
