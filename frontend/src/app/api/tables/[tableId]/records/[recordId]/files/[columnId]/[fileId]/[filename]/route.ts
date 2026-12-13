import { NextRequest, NextResponse } from "next/server";
import { bffRefusal } from "@/lib/server-api";
import { ACCESS_TOKEN_COOKIE } from "@/lib/session-cookie";

const BACKEND_URL = process.env.BACKEND_URL || "http://localhost:8000";

/**
 * A record file, read by a player, preview or download link.
 *
 * Neither can set a header, so the selected organization arrives as
 * `organization_id` in the address the upload answered and is copied onto
 * `X-Organization-Id`; membership and the record's grants are still the
 * backend's check. A player asks for byte ranges, and WebKit - Safari, and
 * the desktop app - plays an MP4 only from ranged answers, so the range
 * travels both ways, as it does for a generated clip.
 */
export async function GET(
  request: NextRequest,
  {
    params,
  }: {
    params: Promise<{
      tableId: string;
      recordId: string;
      columnId: string;
      fileId: string;
      filename: string;
    }>;
  },
) {
  try {
    const { tableId, recordId, columnId, fileId, filename } = await params;
    const accessToken = request.cookies.get(ACCESS_TOKEN_COOKIE)?.value;
    if (!accessToken) {
      return bffRefusal("NOT_AUTHENTICATED", 401);
    }

    // Forward the query as it arrived: `organization_id` names the tenant and
    // `download=true` forces a save dialog over the inline disposition.
    const qs = request.nextUrl.searchParams.toString();
    const url =
      `${BACKEND_URL}/api/v1/tables/${encodeURIComponent(tableId)}` +
      `/records/${encodeURIComponent(recordId)}` +
      `/files/${encodeURIComponent(columnId)}/${encodeURIComponent(fileId)}` +
      `/${encodeURIComponent(filename)}${qs ? `?${qs}` : ""}`;
    const organization = request.nextUrl.searchParams.get("organization_id");
    const range = request.headers.get("range");
    const response = await fetch(url, {
      headers: {
        Authorization: `Bearer ${accessToken}`,
        ...(organization ? { "X-Organization-Id": organization } : {}),
        ...(range ? { Range: range } : {}),
      },
    });

    // A range past the end is not a missing file: the length it was refused
    // against goes back with it, as RFC 9110 asks, so the player can recover.
    if (response.status === 416) {
      return new NextResponse(null, {
        status: 416,
        headers: {
          "Content-Range": response.headers.get("content-range") ?? "",
          "Accept-Ranges": response.headers.get("accept-ranges") ?? "bytes",
        },
      });
    }
    if (!response.ok) {
      return bffRefusal("FILE_NOT_FOUND", response.status);
    }

    const contentType = response.headers.get("content-type") || "application/octet-stream";
    const disposition = response.headers.get("content-disposition");
    const contentRange = response.headers.get("content-range");
    // The length only where the body arrives as the backend sent it: `fetch`
    // decodes a compressed body, and the encoded length would cut it short.
    const contentLength = response.headers.get("content-encoding")
      ? null
      : response.headers.get("content-length");

    // Piped through, never read whole: a record file runs to 50 MiB, and a
    // player's range request is not a reason to hold it in this process.
    // Nothing here is cacheable: the answer depends on the caller's grants.
    return new NextResponse(response.body, {
      status: response.status,
      headers: {
        "Accept-Ranges": response.headers.get("accept-ranges") ?? "bytes",
        ...(contentRange ? { "Content-Range": contentRange } : {}),
        ...(contentLength ? { "Content-Length": contentLength } : {}),
        "Content-Type": contentType,
        ...(disposition ? { "Content-Disposition": disposition } : {}),
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        // Override the global X-Frame-Options: DENY from next.config.ts so an
        // inline PDF can embed from the same origin; a stricter policy the
        // backend chose for the bytes themselves stands.
        "X-Frame-Options": "SAMEORIGIN",
        "Content-Security-Policy":
          response.headers.get("content-security-policy") ?? "frame-ancestors 'self'",
      },
    });
  } catch {
    return bffRefusal("INTERNAL_SERVER_ERROR", 500);
  }
}
