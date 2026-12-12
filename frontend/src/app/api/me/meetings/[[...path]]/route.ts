import { platformProxy } from "@/lib/platform-proxy";

// The person's own detected meetings in the active organization (#457):
// org-scoped, so through the shared forwarder that carries the organization header.
export const { GET, POST, PUT, PATCH, DELETE } = platformProxy();
