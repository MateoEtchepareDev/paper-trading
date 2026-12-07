import js from "@eslint/js";
import globals from "globals";
import i18next from "eslint-plugin-i18next";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    ignores: [
      "dist",
      "node_modules",
      "playwright-report",
      "test-results",
      "openapi.json",
      "src/api/schema.d.ts",
    ],
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: { ecmaVersion: 2022, globals: globals.browser },
    plugins: { "react-hooks": reactHooks, "react-refresh": reactRefresh, i18next },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": ["error", { allowConstantExport: true }],
      // Every visible string goes through t(): raw text and literal JSX attributes are refused.
      "i18next/no-literal-string": ["error", { mode: "jsx-only", "jsx-attributes": { include: ["aria-label", "title", "alt", "placeholder"] } }],
    },
  },
  {
    files: ["tests/**", "e2e/**", "**/*.config.{js,ts}"],
    rules: { "i18next/no-literal-string": "off" },
  },
  {
    files: ["**/*.js", "scripts/**"],
    languageOptions: { globals: globals.node },
  },
);
