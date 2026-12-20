/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  async redirects() {
    return [{ source: "/chat", destination: "/support", permanent: false }];
  },
};

export default nextConfig;
