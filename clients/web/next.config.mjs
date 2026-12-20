const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "same-origin" },
];

export default {
  poweredByHeader: false,
  compress: false,
  async headers() {
    return [
      { source: "/:path*", headers: securityHeaders },
      {
        source: "/api/:path*",
        headers: [{
          key: "Content-Security-Policy",
          value: "default-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        }],
      },
    ];
  },
};
