// Lint for the page scripts (deck/static): type-aware rules on plain JS checked through tsconfig.json (checkJs),
// aimed at habits common in AI-written code: swallowed errors, unhandled promises, non-exhaustive switches,
// deep nesting and long branchy functions.
import tseslint from "typescript-eslint";
import llm from "eslint-plugin-llm-core";
import slop from "eslint-plugin-slop";

// eslint-plugin-llm-core rules that fit plain browser JS (magic-number, naming and logging rules left out: too noisy for UI code)
const llmRules = Object.fromEntries([
  "no-empty-catch", "no-swallowed-errors", "no-async-array-callbacks", "no-commented-out-code", "no-redundant-comments",
  "no-llm-artifacts", "no-redundant-logic", "no-hallucinated-local-imports", "no-debug-scaffolding", "prefer-early-return",
  "uninvoked-array-callback", "no-incorrect-sort", "throw-error-objects", "bad-comparison-sequence", "bad-min-max-func",
  "no-type-system-bypass", "no-inline-disable", "no-unbounded-promise-all", "no-async-promise-executor", "missing-throw",
  "no-dynamic-code-execution", "no-widen-then-assert", "no-known-value-widening",
].map(r => [`llm-core/${r}`, "error"]));

export default tseslint.config(
  { files: ["deck/static/app/*.js", "deck/static/screen.js", "deck/static/sw.js"],
    extends: [tseslint.configs.recommendedTypeChecked],
    plugins: { "llm-core": llm, slop },
    languageOptions: { parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname } },
    rules: {
      ...llmRules,
      // eslint-plugin-slop (antfu): one-use wrappers, padded comments and inflated words
      "slop/no-trivial-functions": "error", "slop/max-comment-length": "error", "slop/no-jargon": "error",
      "slop/no-static-only-class": "error", "slop/no-chained-type-assertions": "error",
      "@typescript-eslint/switch-exhaustiveness-check": "error",
      "@typescript-eslint/no-floating-promises": "error",
      "@typescript-eslint/no-explicit-any": "error",
      "no-empty": ["error", { allowEmptyCatch: false }],
      "complexity": ["error", 10],
      "max-depth": ["error", 3],
      "max-lines-per-function": ["error", { max: 60, skipBlankLines: true, skipComments: true }],
      "max-params": ["error", 4],
      "no-nested-ternary": "error",
      "eqeqeq": ["error", "smart"],
      "no-var": "error",
      "prefer-const": "error",
    } },
);
