/**
 * @vitest-environment node
 *
 * A server route: it runs where the BFF runs, not in a browser-shaped global.
 */
import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ACCESS_TOKEN_COOKIE } from "@/lib/session-cookie";
import { GET } from "./route";

const params = Promise.resolve({
  tableId: "t 1",
  recordId: "r1",
  columnId: "c1",
  fileId: "f1",
  filename: "clip one.mp4",
});

function request(url: string, headers: Record<string, string> = {}, signedIn = true) {
  return new NextRequest(url, {
    headers: {
      ...(signedIn ? { cookie: `${ACCESS_TOKEN_COOKIE}=tok-1` } : {}),
      ...headers,
    },
  });
}

const URL_ = "http://localhost:3000/api/tables/t%201/records/r1/files/c1/f1/clip%20one.mp4";

function serve(body: BodyInit | null, status = 200, headers: Record<string, string> = {}) {
  const fetchMock = vi.fn().mockResolvedValue(new Response(body, { status, headers }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe("reading a record file", () => {
  it("refuses a caller with no session, without asking the backend", async () => {
    const fetchMock = serve("bytes");

    const response = await GET(request(URL_, {}, false), { params });

    expect(response.status).toBe(401);
    expect(await response.json()).toEqual({ code: "NOT_AUTHENTICATED" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards the organization, the range and the query, and pipes the answer back", async () => {
    const fetchMock = serve("partial", 206, {
      "content-type": "video/mp4",
      "content-disposition": 'inline; filename="clip one.mp4"',
      "content-range": "bytes 0-6/100",
      "content-length": "7",
      "accept-ranges": "bytes",
      "content-security-policy": "sandbox",
    });

    const response = await GET(
      request(`${URL_}?organization_id=org-1&download=true`, { range: "bytes=0-6" }),
      { params },
    );

    expect(fetchMock).toHaveBeenCalledWith(
      "http://localhost:8000/api/v1/tables/t%201/records/r1/files/c1/f1/clip%20one.mp4" +
        "?organization_id=org-1&download=true",
      {
        headers: {
          Authorization: "Bearer tok-1",
          "X-Organization-Id": "org-1",
          Range: "bytes=0-6",
        },
      },
    );
    expect(response.status).toBe(206);
    expect(await response.text()).toBe("partial");
    expect(response.headers.get("content-type")).toBe("video/mp4");
    expect(response.headers.get("content-disposition")).toContain("clip one.mp4");
    expect(response.headers.get("content-range")).toBe("bytes 0-6/100");
    expect(response.headers.get("content-length")).toBe("7");
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(response.headers.get("x-frame-options")).toBe("SAMEORIGIN");
    expect(response.headers.get("content-security-policy")).toBe("sandbox");
  });

  it("defaults the type and framing, and drops the length of a decoded body", async () => {
    serve(new Uint8Array([1, 2, 3]), 200, {
      "content-encoding": "gzip",
      "content-length": "999",
    });

    const response = await GET(request(URL_), { params });

    expect(response.headers.get("content-type")).toBe("application/octet-stream");
    expect(response.headers.get("content-length")).toBeNull();
    expect(response.headers.get("content-disposition")).toBeNull();
    expect(response.headers.get("content-range")).toBeNull();
    expect(response.headers.get("accept-ranges")).toBe("bytes");
    expect(response.headers.get("content-security-policy")).toBe("frame-ancestors 'self'");
  });

  it("answers a range past the end with the length it was refused against", async () => {
    serve(null, 416, { "content-range": "bytes */100" });

    const response = await GET(request(URL_, { range: "bytes=200-" }), { params });

    expect(response.status).toBe(416);
    expect(response.headers.get("content-range")).toBe("bytes */100");
    expect(response.headers.get("accept-ranges")).toBe("bytes");
  });

  it("passes a backend refusal on as its own status", async () => {
    serve("no", 404);

    const response = await GET(request(URL_), { params });

    expect(response.status).toBe(404);
    expect(await response.json()).toEqual({ code: "FILE_NOT_FOUND" });
  });

  it("says so plainly when the backend cannot be reached", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("down")));

    const response = await GET(request(URL_), { params });

    expect(response.status).toBe(500);
    expect(await response.json()).toEqual({ code: "INTERNAL_SERVER_ERROR" });
  });
});
