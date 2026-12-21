import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // A turn can chain several agents (minutes); the dev proxy's 30 s default cuts it off.
  experimental: { proxyTimeout: 900_000 },
  async rewrites() {
    const backend = process.env.BACKEND_URL || "http://127.0.0.1:8000";
    return [
      {
        source: "/api/:path*",
        destination: `${backend}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
