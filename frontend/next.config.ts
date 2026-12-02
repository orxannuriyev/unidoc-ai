import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // the /api proxy must pass the answer stream (SSE) through unbuffered
  compress: false,
  // Tree-shaken ECharts: only `echarts/core` + the parts registered in src/components/charts/echarts-setup.ts.
  transpilePackages: ["echarts", "zrender"],
  // one public origin: the browser calls /api/* on this server, which forwards to the local backend
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${process.env.BACKEND_URL ?? "http://localhost:8000"}/api/:path*` }];
  },
};

export default nextConfig;
