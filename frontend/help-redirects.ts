import { readFile } from "node:fs/promises";
import { join } from "node:path";

interface HelpRedirect {
  source: string;
  destination: string;
  permanent: false;
}

function safePath(value: string): boolean {
  return (
    /^[A-Za-z0-9_./-]+$/.test(value) &&
    value.split("/").every((part) => part !== "" && part !== "." && part !== "..")
  );
}

export async function readHelpRedirects(): Promise<HelpRedirect[]> {
  // Built by MkDocs, so aliases name only published files. A missing build is an
  // error: silently omitting these would ship broken existing article links.
  const raw: unknown = JSON.parse(
    await readFile(join(process.cwd(), "public/help/t3-help-aliases.json"), "utf8"),
  );
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    throw new Error("Build help before the frontend: invalid help alias manifest");
  }
  if (!("" in raw) || raw[""] !== "index.html") {
    throw new Error("Build help before the frontend: missing help home alias");
  }
  return Object.entries(raw).map(([source, destination]) => {
    if (
      (source !== "" && !safePath(source)) ||
      typeof destination !== "string" ||
      !safePath(destination) ||
      !destination.endsWith(".html") ||
      source === destination
    ) {
      throw new Error("Build help before the frontend: unsafe help alias");
    }
    return {
      source: `/help${source ? `/${source}` : ""}`,
      destination: `/help/${destination}`,
      permanent: false,
    };
  });
}
