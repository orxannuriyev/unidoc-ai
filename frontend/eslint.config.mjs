import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

export default defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      // Fixtures are for component dev only; pages must never import them (DESIGN §13: no placeholder values in views).
      "no-restricted-imports": ["error", { patterns: [{ group: ["**/dev/fixtures*", "@/dev/*"], message: "Fixtures must never be imported by app code." }] }],
    },
  },
  globalIgnores([".next/**", "out/**", "build/**", "next-env.d.ts", "design/**"]),
]);
