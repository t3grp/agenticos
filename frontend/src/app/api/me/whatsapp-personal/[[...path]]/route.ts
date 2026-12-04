import { platformProxy } from "@/lib/platform-proxy";

// Keep this personal org-scoped route on the authenticated, no-store proxy.
// These are the only verbs the consent, pairing and cleanup lifecycle needs.
export const { GET, POST, DELETE } = platformProxy();
