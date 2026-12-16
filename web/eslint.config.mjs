import next from "eslint-config-next/core-web-vitals";
import typescript from "eslint-config-next/typescript";

const config = [
  {
    ignores: [
      ".next/**",
      "coverage/**",
      "playwright-report/**",
      "test-results/**",
      "next-env.d.ts",
      "src/lib/schema.d.ts",
    ],
  },
  ...next,
  ...typescript,
  {
    rules: {
      // Text from runs is only ever rendered as text (invariant I-8).
      "react/no-danger": "error",
    },
  },
];

export default config;
