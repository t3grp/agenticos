import { stat } from "node:fs/promises";
import { join } from "node:path";

import { readHelpRedirects } from "./help-redirects";

export async function checkHelpArtifact(): Promise<void> {
  const redirects = await readHelpRedirects();
  const required = new Set([
    "help/404.html",
    "help/LICENSE",
    "help/NOTICE",
    "help/assets/lib/mermaid-12.1.0.min.js",
    "help/search/search_index.json",
    ...redirects.map(({ destination }) => destination.slice(1)),
  ]);
  for (const name of required) {
    const file = await stat(join(process.cwd(), "public", name));
    if (!file.isFile()) throw new Error(`Missing built help file: ${name}`);
  }
}
