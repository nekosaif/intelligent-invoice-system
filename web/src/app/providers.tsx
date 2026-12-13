"use client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ApiError } from "@/lib/api";
// For its popstate listener, which must be added before the router's (see the file).
import "@/lib/unsaved";

const MOCK = process.env.NODE_ENV === "development" && process.env.NEXT_PUBLIC_MOCK_API === "1";

export function Providers({ children }: { children: React.ReactNode }) {
  const [client] = useState(() => new QueryClient({
    defaultOptions: {
      queries: {
        // retry only what can heal: network blips and 5xx
        retry: (n, e) => n < 2 && e instanceof ApiError && (e.status === 0 || e.status >= 500),
      },
    },
  }));
  const [ready, setReady] = useState(!MOCK);
  useEffect(() => {
    if (MOCK) import("@/mocks/browser").then((m) => m.startMocks()).then(() => setReady(true));
  }, []);
  return <QueryClientProvider client={client}>{ready ? children : null}</QueryClientProvider>;
}
