import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

// HRP-1390: lib files still importing from components.
const LIB_IMPORTS_COMPONENTS_DEBT = [
  "src/lib/api/specializations.ts",
  "src/lib/ee-hooks.tsx",
];

// A layer is reached through its alias or by climbing out with `../`.
const layerImports = (name, message) => [
  { group: [`@/${name}/**`], message },
  { regex: `^(\\.\\./)+${name}(/|$)`, message },
];
const NO_APP_IMPORTS = layerImports(
  "app",
  "components, lib and hooks must not import from app/: move the shared piece down into components/ or lib/.",
);
const NO_COMPONENTS_IMPORTS = layerImports(
  "components",
  "lib and hooks must not import from components/: keep the shared type or helper in lib/ and let the component import it.",
);

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
  ]),
  {
    // HRP-482: user-facing copy must come from the i18n catalogs — string
    // literals rendered by JSX (bare text children AND literal/template
    // strings in expression children, via noStrings) are a missed
    // translation. Props stay out of scope on purpose (ignoreProps: true):
    // checking them flags ~10k className/variant/testid values for a
    // handful of real strings — prop copy was translated in F2 and is
    // guarded by review. Punctuation/glyph-only strings are allowed below.
    // Intentional English surfaces carry a targeted eslint-disable with a
    // reason (e.g. global-error.tsx renders outside NextIntlClientProvider).
    // HRP-512: src/lib, src/hooks and src/context render JSX too
    // (turnstile gate, ws provider, ee hooks) — they were outside the
    // original scope and drifted back into English literals.
    files: [
      "src/app/**/*.tsx",
      "src/components/**/*.tsx",
      "src/lib/**/*.tsx",
      "src/hooks/**/*.tsx",
      "src/context/**/*.tsx",
    ],
    rules: {
      "react/jsx-no-literals": [
        "error",
        {
          noStrings: true,
          ignoreProps: true,
          allowedStrings: [
            // Punctuation / separators / glyphs — locale-neutral.
            "—",
            "–",
            "-",
            "·",
            "•",
            "●",
            "*",
            "%",
            "/",
            "(",
            ")",
            ":",
            ".",
            ",",
            "#",
            "…",
            "...",
            "✓",
            "✗",
            "✕",
            "×",
            "✎",
            "←",
            "→",
            "ⓘ",
            "(i)",
            "⚡",
            "💡",
            "Δ",
            "·✓",
            "(~",
            "“",
            "”",
            "&ldquo;",
            "&rdquo;",
            "&middot;",
            "⌘K",
            // Units / counters — not translated.
            "v",
            "h",
            "KB)",
            "MB/s",
            "/ 2000",
            "---",
            // Verbatim tokens: ISO currency codes, brand/format names,
            // Manager/AI score abbreviations.
            "USD",
            "EUR",
            "GBP",
            "RUB",
            "LinkedIn",
            "XLSX",
            "M:",
            "AI:",
            "M&nbsp;",
            "AI&nbsp;",
          ],
        },
      ],
    },
  },
  // HRP-1390, HRP-1420: structural ratchets. Today's `fetch` and `confirm()`
  // calls are counted per file in eslint-suppressions.json: one more is an
  // error, one fewer fails the lint until the entry is lowered with
  // `npx eslint --prune-suppressions`. The counts only shrink: fix the code
  // instead of raising one. An entry for a file that is absent from a build
  // (enterprise-only pages) is harmless, but pruning there deletes it: prune
  // only in a tree that has every page.
  {
    // `api` from @/lib/api is the one way to the backend: it refreshes the
    // token on 401, sends the locale header and reports credit limits.
    // checkGlobalObject also catches window.fetch and globalThis.fetch.
    // The client itself is ignored. The counted calls are there for a reason:
    // - public pages and calls with no session, which must not start the
    //   auto-logout pipeline: forgot-password, reset-password, consent/[token],
    //   reports/share/[token], share-card, lib/api/public-check;
    // - not our API: the presigned S3 upload (lib/interview-upload) and the
    //   health probe (use-celery-health).
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/__tests__/**", "src/lib/api/index.ts"],
    rules: {
      "no-restricted-globals": [
        "error",
        {
          globals: [
            {
              name: "fetch",
              message:
                "Call the backend through `api` from @/lib/api: a bare fetch skips the token refresh on 401 and the locale header.",
            },
          ],
          checkGlobalObject: true,
        },
      ],
    },
  },
  {
    // Native dialogs cannot be localized, styled or reached by a testid.
    // The rule only says "Unexpected confirm": ask with `ConfirmDialog` from
    // @/components/confirm-dialog instead.
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/__tests__/**"],
    rules: { "no-alert": "error" },
  },
  {
    // TypeScript merges a second `interface X` into the first without a
    // word, so a type can be declared twice and drift apart. The rule also
    // reports a `const X` next to a `type X`, whatever the option says; src
    // has no such pair. If that idiom is ever wanted, give the type another
    // name, or disable the rule on that line with the reason.
    files: ["src/**/*.{ts,tsx}"],
    rules: {
      "@typescript-eslint/no-redeclare": [
        "error",
        { ignoreDeclarationMerge: false },
      ],
    },
  },
  {
    // Layers point one way: app -> components -> lib/hooks. Only `import`
    // and `export ... from` are checked: a dynamic import() or a require()
    // is not seen (the code has none across layers today).
    files: ["src/{components,lib,hooks}/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": ["error", { patterns: NO_APP_IMPORTS }],
    },
  },
  {
    files: ["src/{lib,hooks}/**/*.{ts,tsx}"],
    ignores: LIB_IMPORTS_COMPONENTS_DEBT,
    rules: {
      "no-restricted-imports": [
        "error",
        { patterns: [...NO_APP_IMPORTS, ...NO_COMPONENTS_IMPORTS] },
      ],
    },
  },
]);

export default eslintConfig;
