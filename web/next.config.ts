import type { NextConfig } from "next";

const config: NextConfig = {
  // A self-contained server for the image (Dockerfile).
  output: "standalone",
  outputFileTracingRoot: import.meta.dirname,
  poweredByHeader: false,
  // No images are optimised, so the endpoint isn't there to attack.
  images: { unoptimized: true },
  typedRoutes: true,
};

export default config;
