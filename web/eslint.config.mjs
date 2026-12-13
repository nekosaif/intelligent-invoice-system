import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const config = [
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      "react/no-danger": "error",
      "@typescript-eslint/no-unused-vars": ["warn", { ignoreRestSiblings: true }],
    },
  },
  { ignores: [".next/**", "node_modules/**", "public/mockServiceWorker.js", "next-env.d.ts"] },
];

export default config;
