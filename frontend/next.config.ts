import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // Tree-shaken ECharts: only `echarts/core` + the parts registered in src/components/charts/echarts-setup.ts.
  transpilePackages: ["echarts", "zrender"],
};

export default nextConfig;
