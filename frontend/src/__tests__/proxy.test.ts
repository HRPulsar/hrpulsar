import { describe, it, expect, vi, beforeEach } from "vitest";

// Track calls
let redirectTarget: string | URL = "";
let redirectStatus: number | undefined;
// HRP-924: NextResponse.rewrite target (the check host's short URLs).
let rewriteTarget = "";
let nextHeaders: Map<string, string> = new Map();
// i18n (F1): response cookies set by withLocaleCookie
let setCookies: Map<string, string> = new Map();
let setCookieOptions: Map<string, unknown> = new Map();

function mockCookies() {
  return {
    set: (name: string, value: string, options?: unknown) => {
      setCookies.set(name, value);
      setCookieOptions.set(name, options);
    },
    get: (name: string) =>
      setCookies.has(name) ? { name, value: setCookies.get(name) } : undefined,
  };
}

vi.mock("next/server", () => ({
  NextRequest: class {},
  // `new NextResponse(body, init)` - a bare status answer (D2: 404).
  NextResponse: Object.assign(function (
    body: unknown,
    init?: { status?: number; headers?: Record<string, string> },
  ) {
    return { type: "status", body, status: init?.status, headers: new Headers(init?.headers), cookies: mockCookies() };
  }, {
    redirect(url: string | URL, status?: number) {
      redirectTarget = url;
      redirectStatus = status;
      const headers = new Map<string, string>();
      return {
        type: "redirect",
        url,
        status,
        headers: {
          set: (k: string, v: string) => headers.set(k, v),
          get: (k: string) => headers.get(k),
        },
        cookies: mockCookies(),
      };
    },
    rewrite(url: URL) {
      rewriteTarget = url.toString();
      return { type: "rewrite", url, headers: new Map(), cookies: mockCookies() };
    },
    next() {
      nextHeaders = new Map();
      return {
        type: "next",
        headers: { set: (k: string, v: string) => nextHeaders.set(k, v), get: (k: string) => nextHeaders.get(k) },
        cookies: mockCookies(),
      };
    },
  }),
}));

function makeRequest(
  path: string,
  opts: {
    host?: string;
    hasToken?: boolean;
    demoSession?: boolean;
    localeCookie?: string;
    acceptLanguage?: string;
    /** ?lang= carried by an invitation link (HRP-516). */
    lang?: string;
    method?: string;
    headers?: Record<string, string>;
    /** Other query params, e.g. the invite token. */
    query?: string;
  } = {},
) {
  const host = opts.host || "app.hrpulsar.com";
  const params = [opts.query, opts.lang ? `lang=${opts.lang}` : ""].filter(
    Boolean,
  );
  const search = params.length ? `?${params.join("&")}` : "";
  const url = `https://${host}${path}${search}`;
  const headerInit: Record<string, string> = { host, ...opts.headers };
  if (opts.acceptLanguage) headerInit["accept-language"] = opts.acceptLanguage;
  return {
    method: opts.method ?? "GET",
    nextUrl: {
      pathname: path,
      search,
      searchParams: new URLSearchParams(search),
    },
    // A real Headers instance — publicAssessmentResponse clones it via
    // `new Headers(request.headers)` for the nonce'd CSP path.
    headers: new Headers(headerInit),
    cookies: {
      get(name: string) {
        if (name === "has_token" && opts.hasToken) return { value: "1" };
        if (name === "demo_session" && opts.demoSession) return { value: "1" };
        if (name === "NEXT_LOCALE" && opts.localeCookie)
          return { value: opts.localeCookie };
        return undefined;
      },
    },
    url,
  };
}

let proxy: (req: unknown) => {
  type: string;
  status?: number;
  headers?: { get: (k: string) => string | undefined };
};

beforeEach(async () => {
  vi.resetModules();
  redirectTarget = "";
  redirectStatus = undefined;
  nextHeaders = new Map();
  setCookies = new Map();
  setCookieOptions = new Map();
  rewriteTarget = "";
  // The public check is off unless a test turns it on (HRP-924).
  vi.stubEnv("PUBLIC_CHECK_ENABLED", "");
  vi.stubEnv("PUBLIC_CHECK_HOST", "");
  vi.stubEnv("NEXT_PUBLIC_MARKETING_DOMAIN", "hrpulsar.com");
  vi.stubEnv("NEXT_PUBLIC_APP_DOMAIN", "app.hrpulsar.com");
  const mod = await import("../proxy");
  proxy = mod.proxy as typeof proxy;
});

// ─── App domain ─────────────────────────────────────────────

describe("app domain (app.hrpulsar.com)", () => {
  const host = "app.hrpulsar.com";

  it("redirects / to /login when unauthenticated", () => {
    proxy(makeRequest("/", { host }));
    expect(redirectTarget.toString()).toContain("/login");
    expect(redirectStatus).toBe(307);
  });

  it("redirects / to /dashboard when authenticated", () => {
    proxy(makeRequest("/", { host, hasToken: true }));
    expect(redirectTarget.toString()).toContain("/dashboard");
  });

  it("serves /login for unauthenticated users", () => {
    const result = proxy(makeRequest("/login", { host }));
    expect(result.type).toBe("next");
  });

  it("redirects /login to /dashboard when authenticated", () => {
    proxy(makeRequest("/login", { host, hasToken: true }));
    expect(redirectTarget.toString()).toContain("/dashboard");
  });

  it("serves /dashboard for authenticated users", () => {
    const result = proxy(makeRequest("/dashboard", { host, hasToken: true }));
    expect(result.type).toBe("next");
  });

  it("redirects /dashboard to /login when unauthenticated", () => {
    proxy(makeRequest("/dashboard", { host }));
    expect(redirectTarget.toString()).toContain("/login");
  });

  // HRP-389: marketing routes moved to the standalone marketing/ app —
  // stray hits on the app domain bounce to the marketing domain.
  it("redirects /pricing to marketing domain", () => {
    proxy(makeRequest("/pricing", { host }));
    expect(redirectTarget).toBe("https://hrpulsar.com/pricing");
    expect(redirectStatus).toBe(307);
  });

  it("redirects /methodology/ai-fluency to marketing domain", () => {
    proxy(makeRequest("/methodology/ai-fluency", { host }));
    expect(redirectTarget).toBe("https://hrpulsar.com/methodology/ai-fluency");
    expect(redirectStatus).toBe(307);
  });

  // HRP-389: public company profiles are served by the app (no auth), not
  // bounced to the marketing site.
  it("serves /company/[slug] without auth (public company profile)", () => {
    const result = proxy(makeRequest("/company/acme", { host }));
    expect(result.type).toBe("next");
  });

  it("serves /company as app route for authenticated users", () => {
    const result = proxy(makeRequest("/company", { host, hasToken: true }));
    expect(result.type).toBe("next");
  });

  it("serves /company/divisions/* as app route for authenticated users", () => {
    const result = proxy(makeRequest("/company/divisions/abc-123", { host, hasToken: true }));
    expect(result.type).toBe("next");
  });

  it("redirects /company/profile to /login when unauthenticated (app route, not public profile)", () => {
    proxy(makeRequest("/company/profile", { host }));
    expect(redirectTarget.toString()).toContain("/login");
  });

  it("redirects /company/specializations to /login when unauthenticated (app route, not public profile)", () => {
    proxy(makeRequest("/company/specializations", { host }));
    expect(redirectTarget.toString()).toContain("/login");
  });

  it("sets X-Robots-Tag on app routes", () => {
    const result = proxy(makeRequest("/dashboard", { host, hasToken: true }));
    expect(result.headers?.get("X-Robots-Tag")).toBe("noindex, nofollow");
  });

  it("sends no Referer from the import of saved public checks (its bearer link)", () => {
    const result = proxy(makeRequest("/coverage/saved-checks", { host, hasToken: true }));
    expect(result.headers?.get("Referrer-Policy")).toBe("no-referrer");
    expect(proxy(makeRequest("/coverage", { host, hasToken: true })).headers?.get("Referrer-Policy")).toBeUndefined();
  });

  it("serves /robots.txt without auth (disallow-all route must be reachable)", () => {
    const result = proxy(makeRequest("/robots.txt", { host }));
    expect(result.type).toBe("next");
  });

  it("serves /platform for authenticated users", () => {
    const result = proxy(makeRequest("/platform", { host, hasToken: true }));
    expect(result.type).toBe("next");
  });

  it("serves /settings for authenticated users", () => {
    const result = proxy(makeRequest("/settings/profile", { host, hasToken: true }));
    expect(result.type).toBe("next");
  });

  it("serves /accept-invite even when authenticated", () => {
    const result = proxy(makeRequest("/accept-invite?token=abc123", { host, hasToken: true }));
    expect(result.type).toBe("next");
  });

  it("serves /magic-login without auth (approval link from the signup email)", () => {
    const result = proxy(makeRequest("/magic-login?token=abc123", { host }));
    expect(result.type).toBe("next");
  });

  it.each(["/magic-login", "/verify-email", "/reset-password"])(
    "serves %s with its token even when authenticated",
    (path) => {
      const result = proxy(makeRequest(`${path}?token=abc123`, { host, hasToken: true }));
      expect(result.type).toBe("next");
    },
  );

  it("serves /register during a demo session instead of bouncing into the sandbox", () => {
    const result = proxy(
      makeRequest("/register", { host, hasToken: true, demoSession: true }),
    );
    expect(result.type).toBe("next");
  });

  it("serves /login during a demo session", () => {
    const result = proxy(
      makeRequest("/login", { host, hasToken: true, demoSession: true }),
    );
    expect(result.type).toBe("next");
  });

  it("still redirects / to /dashboard during a demo session", () => {
    proxy(makeRequest("/", { host, hasToken: true, demoSession: true }));
    expect(redirectTarget.toString()).toContain("/dashboard");
  });

  it("opens nothing around the retired /recruitment/invite/<token> to a guest (HRP-1431)", () => {
    // The link itself never gets here: next.config.ts redirects it first.
    for (const path of ["/recruitment/invite/some-token/more", "/recruitment/invite/"]) {
      const result = proxy(makeRequest(path, { host }));
      expect(result.type).toBe("redirect");
      expect(redirectTarget.toString()).toContain("/login");
    }
  });

  it("serves /recruitment/consent/<token> without auth (token-gated public)", () => {
    const result = proxy(makeRequest("/recruitment/consent/some-token", { host }));
    expect(result.type).toBe("next");
  });

  it("serves /reports/share/<token> without auth (token-gated public)", () => {
    const result = proxy(makeRequest("/reports/share/some-token", { host }));
    expect(result.type).toBe("next");
  });

  it("serves /public/assessments/<token> without auth (HRP-186 invited evaluator)", () => {
    const result = proxy(makeRequest("/public/assessments/some-token", { host }));
    expect(result.type).toBe("next");
    // HRP-359 hardening headers on the invited-evaluator page.
    const csp = result.headers?.get("Content-Security-Policy") ?? "";
    expect(csp).toContain("'nonce-");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(result.headers?.get("X-Robots-Tag")).toContain("noindex");
    expect(result.headers?.get("Referrer-Policy")).toBe("no-referrer");
  });
});

// ─── Misrouted marketing-domain traffic ─────────────────────
// No special handling: the marketing host is served by the standalone
// marketing app; if its traffic ever reaches this app, paths behave like
// any other host — auth wall for app routes, no redirect ping-pong.

describe("marketing domain traffic reaching the app frontend", () => {
  const host = "hrpulsar.com";

  it("does not bounce marketing paths back to the marketing domain (no redirect loop)", () => {
    proxy(makeRequest("/pricing", { host }));
    expect(redirectTarget.toString()).toContain("/login");
  });

  it("puts app deep links behind the auth wall", () => {
    proxy(makeRequest("/dashboard", { host }));
    expect(redirectTarget.toString()).toContain("/login");
  });

  it("still serves /login (auth pages exist on the app frontend)", () => {
    const result = proxy(makeRequest("/login", { host }));
    expect(result.type).toBe("next");
  });

  it("still serves public company profiles", () => {
    const result = proxy(makeRequest("/company/acme", { host }));
    expect(result.type).toBe("next");
  });

  it("redirects / to /login (root is a product entry point everywhere)", () => {
    proxy(makeRequest("/", { host }));
    expect(redirectTarget.toString()).toContain("/login");
  });
});

// ─── Self-hosted fallback ───────────────────────────────────

describe("self-hosted (no domain env vars)", () => {
  beforeEach(async () => {
    vi.resetModules();
    redirectTarget = "";
    redirectStatus = undefined;
    vi.stubEnv("NEXT_PUBLIC_MARKETING_DOMAIN", "");
    vi.stubEnv("NEXT_PUBLIC_APP_DOMAIN", "");
    const mod = await import("../proxy");
    proxy = mod.proxy as typeof proxy;
  });

  // HRP-389: no marketing site in the product frontend — the root is a
  // product entry point in every deployment mode.
  it("redirects / to /login when unauthenticated", () => {
    proxy(makeRequest("/", { host: "localhost:3000" }));
    expect(redirectTarget.toString()).toContain("/login");
  });

  it("redirects / to /dashboard when authenticated", () => {
    proxy(makeRequest("/", { host: "localhost:3000", hasToken: true }));
    expect(redirectTarget.toString()).toContain("/dashboard");
  });

  it("redirects unauthenticated users to /login", () => {
    proxy(makeRequest("/dashboard", { host: "localhost:3000" }));
    expect(redirectTarget.toString()).toContain("/login");
  });

  it("preserves the deep link via ?next= on the login redirect", () => {
    proxy(makeRequest("/assessments/abc", { host: "localhost:3000" }));
    expect(redirectTarget.toString()).toContain("next=%2Fassessments%2Fabc");
  });

  it("redirects authenticated users from /login to /dashboard", () => {
    proxy(makeRequest("/login", { host: "localhost:3000", hasToken: true }));
    expect(redirectTarget.toString()).toContain("/dashboard");
  });

  it("serves /accept-invite even when authenticated", () => {
    const result = proxy(makeRequest("/accept-invite?token=abc123", { host: "localhost:3000", hasToken: true }));
    expect(result.type).toBe("next");
  });

  it("serves /login for unauthenticated users", () => {
    const result = proxy(makeRequest("/login", { host: "localhost:3000" }));
    expect(result.type).toBe("next");
  });

  it("serves /company/[slug] without auth (public company profile)", () => {
    const result = proxy(makeRequest("/company/acme", { host: "localhost:3000" }));
    expect(result.type).toBe("next");
  });

  it("serves /public/assessments/<token> without auth (HRP-186 invited evaluator)", () => {
    const result = proxy(
      makeRequest("/public/assessments/some-token", { host: "localhost:3000" }),
    );
    expect(result.type).toBe("next");
  });
});

// ─── Local dev with domains ─────────────────────────────────

describe("local dev (*.local domains)", () => {
  beforeEach(async () => {
    vi.resetModules();
    redirectTarget = "";
    redirectStatus = undefined;
    vi.stubEnv("NEXT_PUBLIC_MARKETING_DOMAIN", "hrpulsar.local:3000");
    vi.stubEnv("NEXT_PUBLIC_APP_DOMAIN", "app.hrpulsar.local:3000");
    const mod = await import("../proxy");
    proxy = mod.proxy as typeof proxy;
  });

  it("uses http for local domains", () => {
    proxy(makeRequest("/pricing", { host: "app.hrpulsar.local:3000" }));
    expect(redirectTarget).toBe("http://hrpulsar.local:3000/pricing");
    expect(redirectStatus).toBe(307);
  });
});

// ─── i18n locale cookie (F1, HRP-475) ───────────────────────

describe("NEXT_LOCALE cookie", () => {
  const host = "app.hrpulsar.com";

  it("sets the deployment default on first visit", () => {
    proxy(makeRequest("/login", { host }));
    expect(setCookies.get("NEXT_LOCALE")).toBe("en");
    expect(setCookieOptions.get("NEXT_LOCALE")).toEqual({
      path: "/",
      maxAge: 31536000,
      sameSite: "lax",
    });
  });

  it("resolves from Accept-Language when the locale is available", async () => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_AVAILABLE_LOCALES", "de,en");
    const mod = await import("../proxy");
    const localizedProxy = mod.proxy as typeof proxy;
    localizedProxy(
      makeRequest("/login", { host, acceptLanguage: "de-DE,de;q=0.9" }),
    );
    expect(setCookies.get("NEXT_LOCALE")).toBe("de");
    vi.unstubAllEnvs();
  });

  it("ignores Accept-Language locales outside AVAILABLE_LOCALES", () => {
    proxy(makeRequest("/login", { host, acceptLanguage: "de-DE,fr;q=0.9" }));
    expect(setCookies.get("NEXT_LOCALE")).toBe("en");
  });

  it("keeps an existing valid cookie", () => {
    proxy(makeRequest("/login", { host, localeCookie: "en" }));
    expect(setCookies.has("NEXT_LOCALE")).toBe(false);
  });

  it("re-resolves an invalid cookie value", () => {
    proxy(makeRequest("/login", { host, localeCookie: "fr" }));
    expect(setCookies.get("NEXT_LOCALE")).toBe("en");
  });

  it("sets the cookie on the authenticated app path too", () => {
    proxy(makeRequest("/dashboard", { host, hasToken: true }));
    expect(setCookies.get("NEXT_LOCALE")).toBe("en");
  });

  it("does not touch RSC prefetch responses", () => {
    const request = makeRequest("/dashboard", { host, hasToken: true });
    request.headers.set("rsc", "1");
    proxy(request);
    expect(setCookies.has("NEXT_LOCALE")).toBe(false);
  });

  // HRP-516: this shell now carries a language switcher and its invitation
  // link carries ?lang=, so it needs the cookie like every other public
  // surface. The CSP hardening around it is unchanged.
  it("sets the cookie on the hardened public-assessment response", () => {
    proxy(makeRequest("/public/assessments/some-token", { host }));
    expect(setCookies.get("NEXT_LOCALE")).toBe("en");
  });

  it("does not set the cookie on the marketing bounce or robots.txt", () => {
    proxy(makeRequest("/pricing", { host }));
    expect(setCookies.has("NEXT_LOCALE")).toBe(false);
    proxy(makeRequest("/robots.txt", { host }));
    expect(setCookies.has("NEXT_LOCALE")).toBe(false);
  });

  it("skips the authed auth-page redirect (self-heals on the next request)", () => {
    proxy(makeRequest("/login", { host, hasToken: true }));
    expect(setCookies.has("NEXT_LOCALE")).toBe(false);
  });

  // HRP-516: invitation emails append the recipient's locale to the link.
  // It is consumed once — cookie written, parameter stripped by a redirect
  // — so it cannot outlive the user's own later choice (review finding 2).
  describe("?lang= from an invitation link", () => {
    async function localizedProxy() {
      vi.resetModules();
      vi.stubEnv("NEXT_PUBLIC_AVAILABLE_LOCALES", "de,en");
      const mod = await import("../proxy");
      return mod.proxy as typeof proxy;
    }

    it("adopts the locale and redirects to the same URL without lang", async () => {
      const res = (await localizedProxy())(
        makeRequest("/public/assessments/tok", { host, lang: "de" }),
      );
      expect(setCookies.get("NEXT_LOCALE")).toBe("de");
      expect(res.type).toBe("redirect");
      expect(String(redirectTarget)).toBe(
        `https://${host}/public/assessments/tok`,
      );
      // Never 301/308 here: a cached redirect would pin the locale
      // forever (incident 2026-04-30).
      expect(redirectStatus).toBe(307);
      expect(res.headers?.get("Cache-Control")).toBe("no-store");
      vi.unstubAllEnvs();
    });

    it("keeps the rest of the query when stripping lang", async () => {
      (await localizedProxy())(
        makeRequest("/accept-invite", { host, lang: "de", query: "token=tok" }),
      );
      expect(String(redirectTarget)).toBe(
        `https://${host}/accept-invite?token=tok`,
      );
      vi.unstubAllEnvs();
    });

    it("overrides an existing cookie on the link visit itself", async () => {
      (await localizedProxy())(
        makeRequest("/recruitment/consent/tok", {
          host,
          lang: "de",
          localeCookie: "en",
          acceptLanguage: "en-US,en;q=0.9",
        }),
      );
      expect(setCookies.get("NEXT_LOCALE")).toBe("de");
      vi.unstubAllEnvs();
    });

    it("leaves a later switch alone once the parameter is gone", async () => {
      // The reload after the redirect carries no lang, so the cookie the
      // switcher wrote survives — the F5 regression this guards.
      const localized = await localizedProxy();
      localized(makeRequest("/login", { host, localeCookie: "en" }));
      expect(setCookies.has("NEXT_LOCALE")).toBe(false);
      vi.unstubAllEnvs();
    });

    it("does not redirect an RSC navigation", async () => {
      const request = makeRequest("/login", { host, lang: "de" });
      request.headers.set("rsc", "1");
      const res = (await localizedProxy())(request);
      expect(res.type).toBe("next");
      expect(setCookies.has("NEXT_LOCALE")).toBe(false);
      vi.unstubAllEnvs();
    });

    it("ignores a locale this deployment does not ship", () => {
      const res = proxy(makeRequest("/login", { host, lang: "fr", localeCookie: "en" }));
      expect(res.type).not.toBe("redirect");
      expect(setCookies.has("NEXT_LOCALE")).toBe(false);
    });
  });
});

// ─── Public process check host (HRP-924/925) ────────────────

// HRP-1365: an MCP client whose key was refused asks for a login server here.
describe("OAuth discovery", () => {
  beforeEach(() => {
    redirectTarget = "";
  });

  it.each([
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/api/mcp",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-authorization-server/api/mcp",
    "/.well-known/openid-configuration",
    "/.well-known/openid-configuration/api/mcp",
  ])("answers 404 on %s, signed in or not", (path) => {
    for (const hasToken of [false, true]) {
      expect(proxy(makeRequest(path, { hasToken }))).toMatchObject({
        type: "status",
        status: 404,
      });
    }
    expect(redirectTarget).toBe("");
  });

  it("answers a client that registers itself with a JSON 404", () => {
    for (const hasToken of [false, true]) {
      const response = proxy(makeRequest("/register", { method: "POST", hasToken })) as unknown as {
        status: number;
        body: string;
        headers: Headers;
      };
      expect(response.status).toBe(404);
      expect(response.headers.get("content-type")).toBe("application/json");
      expect(JSON.parse(response.body)).toEqual({
        error: "access_denied",
        error_description: expect.stringMatching(/OAuth is not supported.*Authorization header/),
      });
    }
  });

  it("leaves the sign-up page, a server action and other posts alone", () => {
    for (const [path, opts] of [
      ["/register", {}],
      ["/register", { method: "POST", headers: { "next-action": "x" } }],
      ["/login", { method: "POST" }],
    ] as const) {
      expect(proxy(makeRequest(path, opts))).toMatchObject({ type: "next" });
    }
  });

  it.each(["/.well-known/change-password", "/oauth-clients", "/x/.well-known/oauth-a"])(
    "leaves %s behind the auth wall",
    (path) => {
      proxy(makeRequest(path));
      expect(redirectTarget.toString()).toContain("/login?next=");
    },
  );
});

describe("public check host (check.hrpulsar.com)", () => {
  const host = "check.hrpulsar.com";

  function turnOn() {
    vi.stubEnv("PUBLIC_CHECK_ENABLED", "true");
    vi.stubEnv("PUBLIC_CHECK_HOST", host);
  }

  describe("with the service on", () => {
    beforeEach(turnOn);

    it("rewrites / to the input page, keeping the short URL", () => {
      const res = proxy(makeRequest("/", { host, query: "utm_source=linkedin" }));
      expect(res.type).toBe("rewrite");
      expect(rewriteTarget).toBe("https://check.hrpulsar.com/check?utm_source=linkedin");
      expect(redirectTarget).toBe("");
    });

    it("rewrites /r/<token> to the result page", () => {
      const res = proxy(makeRequest("/r/AbC-123_x", { host }));
      expect(res.type).toBe("rewrite");
      expect(rewriteTarget).toBe("https://check.hrpulsar.com/check/r/AbC-123_x");
    });

    // HRP-926: the links of the saving letters and "my checks".
    it.each(["/confirm/tok", "/unsubscribe/tok", "/my", "/my/link", "/my/link/0f8e-11"])(
      "rewrites %s onto its /check page",
      (path) => {
        const res = proxy(makeRequest(path, { host }));
        expect(res.type).toBe("rewrite");
        expect(rewriteTarget).toBe(`https://check.hrpulsar.com/check${path}`);
      },
    );

    it.each(["/confirm", "/unsubscribe", "/unsubscribe/a/b", "/my/a/b/c", "/mine"])(
      "does not serve %s, a near miss of the saving pages",
      (path) => {
        proxy(makeRequest(path, { host }));
        expect(rewriteTarget).toBe("");
        expect(redirectTarget).toBe(`https://app.hrpulsar.com${path}`);
      },
    );

    it("rewrites a client-side navigation too", () => {
      const request = makeRequest("/r/tok", { host });
      request.headers.set("rsc", "1");
      const res = proxy(request);
      expect(res.type).toBe("rewrite");
      expect(rewriteTarget).toBe("https://check.hrpulsar.com/check/r/tok");
      expect(setCookies.has("NEXT_LOCALE")).toBe(false);
    });

    it("makes the locale sticky on the first visit", () => {
      proxy(makeRequest("/", { host }));
      expect(setCookies.get("NEXT_LOCALE")).toBe("en");
    });

    it("sends any other product path to the app host (307, no-store)", () => {
      const res = proxy(makeRequest("/dashboard", { host, query: "a=1" }));
      expect(redirectTarget).toBe("https://app.hrpulsar.com/dashboard?a=1");
      expect(redirectStatus).toBe(307);
      expect(res.headers?.get("Cache-Control")).toBe("no-store");
      expect(rewriteTarget).toBe("");
    });

    it.each(["/login", "/register", "/r/a/b", "/check", "/pricing"])(
      "does not serve %s on the check host",
      (path) => {
        proxy(makeRequest(path, { host }));
        expect(redirectTarget).toBe(`https://app.hrpulsar.com${path}`);
      },
    );

    it.each([
      ["/gallery", "https://check.hrpulsar.com/check/gallery"],
      ["/gallery/month-end-close", "https://check.hrpulsar.com/check/gallery/month-end-close"],
    ])("rewrites the gallery path %s (HRP-930)", (path, target) => {
      const res = proxy(makeRequest(path, { host }));
      expect(res.type).toBe("rewrite");
      expect(rewriteTarget).toBe(target);
      expect(redirectTarget).toBe("");
    });

    it("answers OAuth discovery with a 404 itself", () => {
      const path = "/.well-known/oauth-authorization-server";
      expect(proxy(makeRequest(path, { host }))).toMatchObject({ status: 404 });
      expect(redirectTarget).toBe("");
    });

    it("sends a path deeper than a gallery process to the app host", () => {
      proxy(makeRequest("/gallery/a/b", { host }));
      expect(redirectTarget).toBe("https://app.hrpulsar.com/gallery/a/b");
    });

    it.each([
      "/check/opengraph-image-17fv4v",
      "/check/r/tok/opengraph-image-1hdne6",
      "/check/gallery/opengraph-image-r9cfbj",
      "/check/gallery/hiring/opengraph-image-qg32xd",
    ])("serves the share card %s on the check host (HRP-928)", (path) => {
      expect(proxy(makeRequest(path, { host, query: "8b4c7135" })).type).toBe("next");
      expect(redirectTarget).toBe("");
      expect(rewriteTarget).toBe("");
    });

    it("still sends the other /check pages to the app host", () => {
      proxy(makeRequest("/check/r/tok", { host }));
      expect(redirectTarget).toBe("https://app.hrpulsar.com/check/r/tok");
    });

    it("leaves robots.txt, sitemap.xml and an RSC request outside the check alone", () => {
      expect(proxy(makeRequest("/robots.txt", { host })).type).toBe("next");
      expect(proxy(makeRequest("/sitemap.xml", { host })).type).toBe("next");
      const request = makeRequest("/dashboard", { host });
      request.headers.set("rsc", "1");
      expect(proxy(request).type).toBe("next");
      expect(redirectTarget).toBe("");
    });


    it("matches the host whatever its port", async () => {
      vi.stubEnv("PUBLIC_CHECK_HOST", "check.localhost");
      const res = proxy(makeRequest("/", { host: "check.localhost:3410" }));
      expect(res.type).toBe("rewrite");
      expect(rewriteTarget).toBe("https://check.localhost:3410/check");
    });

    it("consumes ?lang= on the check host itself", async () => {
      vi.resetModules();
      vi.stubEnv("NEXT_PUBLIC_AVAILABLE_LOCALES", "de,en");
      const localized = (await import("../proxy")).proxy as typeof proxy;
      localized(makeRequest("/r/tok", { host, lang: "de" }));
      expect(redirectTarget.toString()).toBe("https://check.hrpulsar.com/r/tok");
      expect(setCookies.get("NEXT_LOCALE")).toBe("de");
      vi.stubEnv("NEXT_PUBLIC_AVAILABLE_LOCALES", "");
    });

    it("falls back to the usual routing when the site names no app host", () => {
      vi.stubEnv("NEXT_PUBLIC_APP_DOMAIN", "");
      proxy(makeRequest("/dashboard", { host }));
      expect(redirectTarget.toString()).toBe(
        "https://check.hrpulsar.com/login?next=%2Fdashboard",
      );
    });

    it("serves /check and /check/r/<token> on the app host without auth", () => {
      expect(proxy(makeRequest("/check", { host: "app.hrpulsar.com" })).type).toBe("next");
      expect(proxy(makeRequest("/check/r/tok", { host: "app.hrpulsar.com" })).type).toBe("next");
      expect(rewriteTarget).toBe("");
      expect(redirectTarget).toBe("");
    });

    it("keeps lookalike app paths behind the auth wall", () => {
      proxy(makeRequest("/checklist", { host: "app.hrpulsar.com" }));
      expect(redirectTarget.toString()).toContain("/login");
    });
  });

  describe("with the service off (on-prem, Community)", () => {
    it.each([
      ["no variables", "", ""],
      ["a host but no switch", "", host],
      ["the switch but no host", "true", ""],
    ])("behaves as before with %s", (_label, enabled, checkHost) => {
      vi.stubEnv("PUBLIC_CHECK_ENABLED", enabled);
      vi.stubEnv("PUBLIC_CHECK_HOST", checkHost);

      proxy(makeRequest("/", { host }));
      expect(redirectTarget.toString()).toBe("https://check.hrpulsar.com/login");
      redirectTarget = "";
      proxy(makeRequest("/r/tok", { host }));
      expect(redirectTarget.toString()).toContain("/login?next=%2Fr%2Ftok");
      redirectTarget = "";
      // /check is an ordinary app path: the auth wall, then the page's 404.
      proxy(makeRequest("/check", { host: "app.hrpulsar.com" }));
      expect(redirectTarget.toString()).toContain("/login?next=%2Fcheck");
      expect(rewriteTarget).toBe("");
    });
  });
});
