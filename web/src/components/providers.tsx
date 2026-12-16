"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { ASKED } from "@/components/ask";
import { ApiError } from "@/lib/api";

export function newQueryClient(): QueryClient {
  const client = new QueryClient({
    defaultOptions: {
      queries: {
        // The API's own answers stand; only a lost connection is retried.
        retry: (count, error) =>
          count < 2 && error instanceof ApiError && error.status === 0,
        refetchOnWindowFocus: false,
        staleTime: 30_000,
      },
    },
  });
  client.setQueryDefaults(ASKED, { gcTime: Infinity });
  return client;
}

export function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(newQueryClient);
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
