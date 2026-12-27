import { platformProxy } from "@/lib/platform-proxy";

// The person's own Overview page in the active organization: org-scoped, so
// through the shared forwarder that carries the organization header.
export const { GET, POST, PUT, PATCH, DELETE } = platformProxy();
