import { readFile } from "node:fs/promises";
import { join } from "node:path";

import { helpContentSecurityPolicy } from "@/lib/help-routing";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(): Promise<Response> {
  // Public files win before this catch-all. Never use a requested path in a
  // filesystem read: every miss receives the one built help error document.
  const html = await readFile(join(process.cwd(), "public/help/404.html"), "utf8");
  return new Response(html, {
    status: 404,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Content-Security-Policy": helpContentSecurityPolicy,
    },
  });
}
