import logging
import re
from email.utils import parseaddr
from pathlib import Path
from typing import ClassVar, Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings

_ADDR_SPEC_RE = re.compile(r"[^\s<>,;'\"]+@[^\s<>,;'\"]+")


def email_address_domain(raw: str) -> str:
    """Domain of the addr-spec in a From-style header value, "" if none.

    ``parseaddr`` alone gives up on display names with unquoted commas or
    ``@`` ("Acme, Inc <hr@acme.example>") and returns an empty address —
    fall back to the last addr-spec-looking token so a working sender is
    not misread as absent. Shared by the brand-default warnings below and
    the SMTP Message-ID derivation (``app.core.email``, HRP-568).
    """
    address = parseaddr(raw)[1]
    if "@" not in address:
        found = _ADDR_SPEC_RE.findall(raw)
        address = found[-1] if found else ""
    _, sep, domain = address.rpartition("@")
    return domain.strip().rstrip(">.").lower() if sep else ""


def _version_from_file() -> str:
    """Read ``__version__`` from version.py — /app in Docker, repo root in dev."""
    here = Path(__file__).resolve()
    for parent in (here.parents[1], here.parents[2]):
        candidate = parent / "version.py"
        if candidate.is_file():
            match = re.search(r'__version__\s*=\s*"([^"]+)"', candidate.read_text())
            if match:
                return match.group(1)
    # A packaged deployment should always ship version.py (HRP-396) — a
    # missing file means the build dropped it, so leave a trace.
    logging.getLogger(__name__).warning("version.py not found; reporting version 'dev'")
    return "dev"


# HRP-1005: every outside company an AI call can hand tenant data to on a
# platform key. AI_PROCESSORS_DEFAULT narrows it per instance; the platform
# admin adjusts it per tenant (tenants.ai_processor_overrides).
AI_PROCESSOR_NAMES: tuple[str, ...] = (
    "anthropic",
    "openai",
    "gemini",
    "yandex",
    "jev",
    "deepgram",
    "assemblyai",
)


class Settings(BaseSettings):
    # App
    # APP_VERSION build-arg overrides when set; empty → read version.py
    # shipped into the image (see backend/Dockerfile) or the repo root in dev
    version: str = Field(
        default="", validation_alias=AliasChoices("app_version", "version")
    )
    debug: bool = False
    deployment_mode: Literal["onprem", "saas"] = "onprem"
    edition: Literal["community", "enterprise"] = "community"
    cors_origins: str = (
        # comma-separated, e.g. "https://hrpulsar.com,https://app.hrpulsar.com".
        # Dev default covers the product app (3100) and the standalone
        # marketing site (3300) whose demo CTA calls the API cross-origin.
        "http://localhost:3100,http://localhost:3300"
    )
    # Base URL used to build tokenised share links (e.g. report sharing).
    # Empty → falls back to the first CORS origin.
    frontend_url: str = ""

    # Interface locales (i18n). AVAILABLE_LOCALES — comma-separated list of
    # UI locales offered by this deployment (which catalogs the language
    # switcher shows), e.g. "de,en". DEFAULT_LOCALE — fallback locale for
    # users/tenants without an explicit choice; must be listed in
    # AVAILABLE_LOCALES. Frontend counterparts: NEXT_PUBLIC_AVAILABLE_LOCALES
    # / NEXT_PUBLIC_DEFAULT_LOCALE (read via lib/locale.ts).
    available_locales: str = "en"
    default_locale: str = "en"

    # White-label branding (HRP-393). Defaults reproduce the stock HRPulsar
    # brand; self-hosted operators override via env (docs/core/docs/
    # SELF_HOSTED.md, "Branding"). Frontend counterparts: NEXT_PUBLIC_BRAND_*.
    brand_name: str = "HRPulsar"
    # Absolute URL of the email-header logo; empty → the stock logo served
    # by the frontend at /brand/logo-horizontal-color-light.png.
    brand_logo_url: str = ""
    # Accent color used for email buttons and links.
    brand_accent_color: str = "#0066FF"

    # Database
    database_url: str = "postgresql+asyncpg://hrpulsar:hrpulsar@localhost:5435/hrpulsar"

    # Redis
    redis_url: str = "redis://localhost:6381"

    # Auth
    jwt_secret: str = "change-me-to-a-random-string"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # AES-GCM key for at-rest encryption of tenant BYOK secrets (LLM / STT
    # API keys configured per-tenant). urlsafe-base64; ≥16 raw bytes.
    # Empty in dev → derived from jwt_secret (see app.core.crypto).
    encryption_key: str = ""

    # AI (optional)
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    # HRP-1244: the platform's Claude calls through Claude Platform on AWS
    # (IAM sign-in, AWS Marketplace billing) instead of ANTHROPIC_API_KEY.
    # AWS credentials come from the standard chain: AWS_ACCESS_KEY_ID /
    # AWS_SECRET_ACCESS_KEY, a profile, or the instance role. A workspace's
    # own Anthropic key (BYOK) still goes to the direct API.
    anthropic_aws_workspace_id: str = ""
    anthropic_aws_region: str = ""
    gemini_api_key: str = ""
    yandex_api_key: str = ""
    # Yandex Cloud folder id — completes short model names into full
    # gpt://<folder>/<model> URIs (HRP-599).
    yandex_folder_id: str = ""
    llm_provider: str = "claude"  # claude, openai, gemini, yandex
    # HRP-936: optional decision provider (Jev by TypeSafe AI). Empty key =
    # feature off: every caller keeps its LLM path. A tenant BYOK row
    # (LLMProviderConfig, provider "jev") wins over this key. The base URL
    # is overridable for a regional endpoint or an egress proxy.
    jev_api_key: str = ""
    jev_base_url: str = "https://api.typesafe.ai"
    # HRP-505: operator escape hatch for the saas SSRF guard on
    # tenant-supplied AI base_url values — comma-separated hostnames that
    # skip validation and IP pinning (e.g. a vetted corporate gateway).
    # Operator-only; never exposed to tenants.
    ai_base_url_allowed_hosts: str = ""
    # HRP-1005: processors every tenant may use on platform keys, comma-separated
    # names from AI_PROCESSOR_NAMES. Empty = all of them but jev (opt-in, a
    # US-hosted API: name it here or allow it per tenant); the platform admin
    # adjusts it per tenant.
    ai_processors_default: str = ""
    # HRP-71 phase 4: per-item delay for the synthetic indicator-stream so the
    # UI counter animates 1/N → N/N. Set to 0 to disable for matrices that
    # produce thousands of indicators.
    ai_progress_step_delay_s: float = 0.04

    # Transcription (optional, recruiting interview module — Phase R3).
    # Every key configured here joins the fallback chain, tried in the
    # order assemblyai → deepgram → yandex_speechkit → whisper (HRP-646).
    # SpeechKit falls back to the YandexGPT service account when no
    # dedicated key is set; its folder comes from `yandex_folder_id`.
    deepgram_api_key: str = ""
    assemblyai_api_key: str = ""
    yandex_speechkit_api_key: str = ""
    # Platform-keyed provider tried first: whisper | deepgram | assemblyai |
    # yandex_speechkit. Empty = the measured order above (HRP-1007). A
    # workspace's own keys still go before any platform key.
    transcription_provider_default: str = ""

    # Email (optional) — Resend (SaaS) or SMTP (self-hosted)
    resend_api_key: str = ""
    # Svix signing secret for the Resend delivery webhook ("whsec_<base64>").
    # Unset → POST /api/webhooks/email refuses every call: an unsigned
    # webhook lets anyone rewrite this tenant's delivery log.
    resend_webhook_secret: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    email_from: str = "HRPulsar <notifications@hrpulsar.com>"
    # Resend audience the moderated /api/signup-request flow mirrors
    # verified leads into.
    resend_signup_audience_id: str = ""

    # Self-serve workspace creation via POST /auth/register (HRP-1039).
    # False closes it on managed/corporate installs where every account
    # arrives by invitation — otherwise anyone on the intranet can start a
    # shadow HR workspace. True by default: community self-hosted onboards
    # its first workspace through /register.
    signup_enabled: bool = True

    # Moderated onboarding (HRP-259..262 — M-wave).
    # Cloudflare Turnstile secret used by POST /api/signup-request; empty
    # disables the bot guard (handy in dev / E2E). Production validator
    # below requires it once the public landing CTA is live.
    signup_turnstile_secret: str = ""
    signup_rate_limit_per_ip_per_hour: int = 5
    signup_verify_token_ttl_hours: int = 24
    magic_login_token_ttl_hours: int = 24

    # Comma-separated trusted-proxy CIDRs / exact IPs for the whole app.
    # Only when the direct socket peer falls into one of these is the
    # ``X-Forwarded-For`` header honoured for client-IP resolution
    # (rate-limit keying). Behind CF+DO LB set this to the edge ranges so
    # per-IP throttles key on the real client, not the shared LB IP, and a
    # forged XFF from a direct hit is ignored. Empty → XFF ignored.
    # Falls back to ``demo_trusted_proxies`` for backward compatibility
    # (see validator below).
    trusted_proxies: str = ""

    # Auth abuse throttles (HRP review P0-5). Per-IP limits on the
    # unauthenticated auth surface to blunt password spraying and
    # mail-bombing (Resend cost). slowapi window syntax.
    auth_rate_limit_login: str = "10/minute"
    auth_rate_limit_register: str = "5/minute"
    auth_rate_limit_email: str = "3/minute"  # forgot/reset/resend/magic
    auth_rate_limit_refresh: str = "30/minute"

    # Recruitment upload ceilings (review P2-34 — moved out of service.py so
    # they're deployment-tunable). Megabytes.
    recruitment_max_attachment_mb: int = 25
    recruitment_max_resume_mb: int = 10
    recruitment_max_bulk_total_mb: int = 100

    # External-evaluator invitation mail throttles (HRP-545 / HRP-576).
    # Both guard the same thing: the product puts an external address in
    # the To: field on an authorized user's word, so a bug or a bored
    # manager must not be able to turn it into a mail bomb.
    # Per invitation: how long one invite stays un-resendable after a
    # resend. Far below the rate a human retries a bounced delivery.
    invite_resend_cooldown_seconds: int = 300
    # Per recipient address: hourly ceiling on invitation emails
    # (new invites *and* resends), well above legitimate bulk use — one
    # evaluator invited for a whole shortlist in one sitting. 0 disables.
    invite_mail_cap_per_recipient_per_hour: int = 20
    # Per user: hourly ceiling on in-product feedback submissions — the
    # endpoint fans out to the operators' chat, and demo sandboxes hand
    # tokens to anonymous visitors (HRP-586/587). 0 disables.
    feedback_rate_limit_per_user_per_hour: int = 5

    # Public API
    public_api_rate_limit: str = "60/minute"
    # HRP-1295: run reports are free writes, so a day's ceiling as well;
    # per bot key, read on every request.
    public_api_runs_rate_limit: str = "60/minute;5000/day"
    public_api_batch_max_items: int = 100

    # E2E testing
    e2e_mode: bool = False

    # Demo sandbox (HRP-249 — D1: Tenant lifecycle).
    # Lifetime of a demo tenant from creation. Default 4 h (HRP-297) —
    # enough for a full evaluation session without keeping abandoned
    # sandboxes around long enough to bloat the BD or hold a concurrency
    # slot. Demo access tokens share this TTL (see
    # ``create_demo_access_token``) so the JWT can't expire before the
    # tenant does.
    demo_session_ttl_seconds: int = 14400
    # Sliding inactivity timeout — purged once no auth'd request has
    # touched the tenant for this many seconds. Pinned to the same 4 h
    # as ``demo_session_ttl_seconds`` so the only way out of a demo
    # session is an explicit logout; the hard ``expires_at`` is what
    # actually reclaims the slot.
    demo_inactivity_ttl_seconds: int = 14400
    # Debounce window for the per-request ``last_active_at`` update so
    # we don't issue a write on every API call.
    demo_activity_touch_debounce_seconds: int = 60

    # Demo sandbox (HRP-251 — D3: POST /api/demo/start).
    # Master kill-switch. False → endpoint returns 503.
    demo_enabled: bool = False
    # Demo sandbox (HRP-252 — D4: AI cost guard).
    # Opt-in panic-button (HRP-264 review). When True, AI tasks
    # (transcribe + analyze) for is_demo tenants skip the real Whisper
    # / LLM calls and use the seed_data fixtures instead.
    # Default False — real provider calls are allowed for demo tenants
    # and capped by the 250-credit budget plus the concurrent-session
    # cap. Flip to True only as an emergency response to abuse; the
    # transcribe + analyze tasks check this flag at call time.
    demo_ai_killswitch: bool = False
    # Hard cap on live demo tenants to bound BD size in the worst case.
    demo_max_concurrent_sessions: int = 50
    # Bonus credits granted to a fresh demo tenant. ~5 full transcribe +
    # analyse cycles, or ~6 reruns of analyse alone (40 each).
    demo_initial_credits: int = 250
    # Per-IP throttle on session creation. 0 disables the throttle.
    demo_rate_limit_per_ip_per_hour: int = 5
    # Cloudflare Turnstile secret; empty string disables bot-guard
    # (handy in dev / E2E).
    demo_turnstile_secret: str = ""
    # Demo sandbox (HRP-253 — D5: outbound integration + upload guard).
    # Per-tenant cap on attachment uploads in one demo session. Counts
    # only S3-backed uploads (``init_interview_upload``); pasted text
    # transcripts don't burn from this budget. 0 disables the counter.
    demo_quota_uploads: int = 2
    # Max bytes for any single demo upload. Half of the regular 10 MiB
    # transcript ceiling — the demo sandbox is meant for snippets, not
    # full HR archives.
    demo_max_upload_mb: int = 5
    # Refresh-cookie attributes for /api/demo/start. ``secure`` should
    # stay True in any HTTPS deploy; ``samesite`` is ``lax`` for the
    # common subdomain layout (demo.hrpulsar.com hosting SPA + API)
    # and would need to be ``none`` for a split-host setup where the
    # SPA and API live on different eTLD+1s. ``domain`` is None →
    # cookie is host-scoped to the API host (sane default).
    demo_cookie_secure: bool = True
    demo_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    demo_cookie_domain: str = ""
    # Comma-separated list of trusted-proxy CIDRs or exact IPs
    # (HRP-276 / M5). Only when the direct socket peer falls into one of
    # these does the router honour the ``X-Forwarded-For`` header for
    # rate-limit keying. Empty list → XFF is ignored and the throttle
    # always keys on the socket peer. Production deployments set this
    # to the front-end edge (Cloudflare ranges, ingress LB CIDR, etc.).
    demo_trusted_proxies: str = ""

    # Billing localization (HRP-451). Core never reads these beyond
    # exposing them; the enterprise billing-profile loader
    # (ee/billing_profile.py) resolves the effective per-site money
    # layer. Empty profile path -> stock USD profile from ee/credits.yaml.
    billing_currency: str = "USD"
    billing_locale: str = "en-US"
    billing_payment_provider: Literal[
        "manual_invoice", "stripe", "yookassa", "none"
    ] = "manual_invoice"
    billing_profile_path: str = ""

    # Sentry (optional)
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = 0.1
    sentry_environment: str = "development"

    # File storage (optional)
    s3_endpoint: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = "hrpulsar"
    # Public base URL for browser-facing presigned links, for deployments
    # where ``s3_endpoint`` is an internal-only address (self-hosted MinIO
    # behind the reverse proxy). SigV4 signatures are host-bound, so the
    # URLs must be signed against the public host up front — they cannot be
    # rewritten after signing. Empty = ``s3_endpoint`` is already publicly
    # reachable (e.g. Cloudflare R2).
    s3_public_endpoint: str = ""
    # Hard cap on any single generic upload routed through the storage
    # service (``POST /files/upload``, ``POST /auth/avatar``). Guards
    # against trivial OOM/DoS from an unbounded ``await file.read()``.
    # Domain-specific ceilings (resume, interview attachment) stay stricter.
    max_upload_mb: int = 10

    # Public process check "AI or Human?" (epic HRP-918, HRP-920): the free
    # check served on its own host. Off by default — an on-prem install has
    # no public surface; SaaS enables it and names the host
    # (check.hrpulsar.com). While on, the host joins CORS_ORIGINS (see
    # ``_public_check_host_into_cors``) and ``public_check_cookie_domain``
    # names the parent domain for the check's cookies when the host sits
    # under the same domain as the app. Ingress is the Caddyfile block keyed
    # on PUBLIC_CHECK_HOST (deploy/Caddyfile, docs/ops/PUBLIC_CHECK_SUBDOMAIN.md).
    public_check_enabled: bool = False
    public_check_host: str = ""
    # Abuse and cost guards of the check (HRP-923), all on its intake
    # (POST /api/public-check/checks); polling a result is never limited.
    # Per-IP throttle in slowapi syntax: a few checks an hour, a couple of
    # dozen a day from one address.
    public_check_rate_limit: str = "5/hour;20/day"
    # Cloudflare Turnstile secret of the check form; the page renders the
    # shared NEXT_PUBLIC_TURNSTILE_SITE_KEY widget, so this is the secret
    # of that widget. Empty skips the captcha (dev, on-prem, E2E); a
    # deployed tier with the check on refuses to start without it.
    public_check_turnstile_secret: str = ""
    # The LLM budget: checks accepted per UTC day across all visitors, then
    # "try again tomorrow". 0 = no cap - refused at startup in
    # production/staging with the check on; recalibrate by the cost per
    # check (HRP-931).
    public_check_daily_limit: int = 500
    # Kill switch: true refuses every new check with the same "try again
    # tomorrow" answer; checks already queued still finish.
    public_check_paused: bool = False
    # Dictation of the description (HRP-947), POST /api/public-check/transcribe:
    # recordings per IP in slowapi syntax (a bucket apart from new checks),
    # and the minutes transcribed per UTC day across all visitors, behind
    # the same pause. 0 = no cap - refused like the LLM budget's.
    public_check_voice_rate_limit: str = "10/hour;30/day"
    public_check_voice_daily_minutes: int = 120

    model_config = {"env_file": "../.env", "extra": "ignore"}

    @property
    def public_check_origin(self) -> str:
        """Origin of the public check host; "" while the check is off."""
        host = self.public_check_host.strip().rstrip("/")
        if not self.public_check_enabled or not host:
            return ""
        return host if "://" in host else f"https://{host}"

    # ponytail: read by nobody until the public check pages set a cookie (HRP-924/925); delete if they never do.
    @property
    def public_check_cookie_domain(self) -> str:
        """Parent domain for the check's cookies; "" keeps them host-scoped.

        Set only when the check host is a subdomain of a domain the app
        itself lives under (FRONTEND_URL or a CORS origin): check.hrpulsar.com
        next to app.hrpulsar.com gives "hrpulsar.com", so a cookie set by
        the check is readable on the app after the visitor signs up. A check
        host on a foreign domain, or an app on localhost, gives "" — the
        cookie then stays on the check host.
        """
        host = urlsplit(self.public_check_origin).hostname or ""
        parent = host.partition(".")[2]
        if "." not in parent:
            return ""
        app_hosts = {
            urlsplit(o.strip()).hostname or ""
            for o in (self.frontend_url, *self.cors_origins.split(","))
            if o.strip()
        }
        app_hosts.discard(host)
        if any(h == parent or h.endswith(f".{parent}") for h in app_hosts):
            return parent
        return ""

    @property
    def available_locales_list(self) -> list[str]:
        """AVAILABLE_LOCALES parsed into an ordered, normalized list."""
        return [
            loc.strip().lower()
            for loc in self.available_locales.split(",")
            if loc.strip()
        ]

    @model_validator(mode="after")
    def _validate_locales(self) -> Settings:
        """Fail fast on a broken locale config instead of serving a UI
        whose language switcher and catalogs disagree with the backend.

        Blank env values mean "unset" (compose files pass locale vars as
        ``${VAR:-}``), not a misconfiguration — coalesce to defaults
        before validating.
        """
        if not self.available_locales.strip():
            self.available_locales = "en"
        locales = self.available_locales_list
        if not locales:
            raise ValueError("AVAILABLE_LOCALES must list at least one locale")
        for loc in locales:
            if not re.fullmatch(r"[a-z]{2}", loc):
                raise ValueError(
                    f"AVAILABLE_LOCALES entry {loc!r} is not a two-letter "
                    "ISO 639-1 code (e.g. 'en', 'de')"
                )
        self.default_locale = self.default_locale.strip().lower()
        if not self.default_locale:
            self.default_locale = locales[0]
        if self.default_locale not in locales:
            raise ValueError(
                f"DEFAULT_LOCALE {self.default_locale!r} is not listed in "
                f"AVAILABLE_LOCALES ({self.available_locales!r})"
            )
        return self

    @model_validator(mode="after")
    def _resolve_version(self) -> Settings:
        # Non-numeric values are not release versions: SaaS compose leaks
        # APP_VERSION=latest (its image-tag selector) into the container env,
        # and stale self-hosted .env files carry APP_VERSION=dev. Fall back
        # to version.py for those instead of reporting them (HRP-396).
        if not re.match(r"\d", self.version or ""):
            self.version = _version_from_file()
        return self

    @model_validator(mode="after")
    def _demo_requires_saas(self) -> Settings:
        """HRP-391: the public-demo sandbox is enterprise-only.

        Community / self-hosted deployments (deployment_mode=onprem) must
        not run the demo contour at all — the router serves 404 and the
        purge beat entries are not scheduled. A config that enables the
        demo outside SaaS is a mistake; fail fast at startup instead of
        silently serving 404s.
        """
        if self.demo_enabled and self.deployment_mode != "saas":
            raise ValueError(
                "DEMO_ENABLED=true requires DEPLOYMENT_MODE=saas — the "
                "public demo sandbox is an enterprise-only feature."
            )
        return self

    @model_validator(mode="after")
    def _anthropic_aws_route(self) -> Settings:
        """HRP-1244: one platform route to Claude, fully specified.

        An AWS workspace is bound to one region, so it needs one; and with
        an API key set as well, which route the platform's calls take would
        be a guess. Both fail at startup, not on the first AI call, and so
        does a region left without its workspace.
        """
        self.anthropic_aws_workspace_id = self.anthropic_aws_workspace_id.strip()
        self.anthropic_aws_region = self.anthropic_aws_region.strip()
        if not self.anthropic_aws_workspace_id:
            if self.anthropic_aws_region:
                raise ValueError(
                    "ANTHROPIC_AWS_REGION is set without ANTHROPIC_AWS_WORKSPACE_ID; "
                    "set both for Claude Platform on AWS, or neither."
                )
            return self
        if not self.anthropic_aws_region:
            raise ValueError(
                "ANTHROPIC_AWS_WORKSPACE_ID requires ANTHROPIC_AWS_REGION, "
                "the AWS region the workspace was created in."
            )
        if self.anthropic_api_key:
            raise ValueError(
                "Set either ANTHROPIC_API_KEY (direct API) or "
                "ANTHROPIC_AWS_WORKSPACE_ID (Claude Platform on AWS), not both."
            )
        return self

    @model_validator(mode="after")
    def _known_ai_processors(self) -> Settings:
        """HRP-1005: a typo must not silently switch a processor off for
        every tenant — refuse to start instead."""
        names = {
            name.strip().lower()
            for name in self.ai_processors_default.split(",")
            if name.strip()
        }
        unknown = sorted(names - set(AI_PROCESSOR_NAMES))
        if unknown:
            raise ValueError(
                f"AI_PROCESSORS_DEFAULT has unknown processors {unknown}; "
                f"known: {', '.join(AI_PROCESSOR_NAMES)}"
            )
        return self

    @model_validator(mode="after")
    def _known_transcription_provider_default(self) -> Settings:
        """HRP-1007: a typo must not silently leave the platform order as
        measured while the operator believes it changed — refuse to start."""
        known = ("whisper", "deepgram", "assemblyai", "yandex_speechkit")
        name = self.transcription_provider_default.strip().lower()
        if name and name not in known:
            raise ValueError(
                f"TRANSCRIPTION_PROVIDER_DEFAULT has unknown provider {name!r}; "
                f"known: {', '.join(known)}"
            )
        self.transcription_provider_default = name
        return self

    @model_validator(mode="after")
    def _demo_secrets_required_in_prod(self) -> Settings:
        """Refuse to start a production/staging deploy with the public
        demo enabled but no spend guard (HRP-276 / H4 + HRP-264 review).

        Dev environments stay permissive so a local ``DEMO_ENABLED=true``
        keeps working without Turnstile credentials. The check fires only
        when both ``demo_enabled`` is True AND ``sentry_environment`` is
        a deployed tier — keeping Sentry as the source of truth for "am
        I in prod" because it's already wired everywhere.

        LLM cost is bounded by ``demo_initial_credits`` plus
        ``demo_max_concurrent_sessions``; the kill-switch is no longer
        required by default. We still demand SOME spend ceiling — a
        config with zero credits AND zero concurrent cap AND no
        kill-switch is rejected, because that combo means "real LLM
        calls, unbounded concurrency, unbounded per-session spend."
        """
        if not self.demo_enabled:
            return self
        env = (self.sentry_environment or "").lower()
        if env not in {"production", "staging"}:
            return self
        if not self.demo_turnstile_secret:
            raise ValueError(
                "DEMO_ENABLED=true requires DEMO_TURNSTILE_SECRET to be "
                f"set in '{env}' environment. Refusing to start with "
                "public demo unprotected by bot guard."
            )
        spend_guard_present = self.demo_ai_killswitch or (
            self.demo_initial_credits > 0 and self.demo_max_concurrent_sessions > 0
        )
        if not spend_guard_present:
            raise ValueError(
                f"DEMO_ENABLED=true in '{env}' requires at least one "
                "LLM spend guard: set DEMO_AI_KILLSWITCH=true OR keep "
                "DEMO_INITIAL_CREDITS>0 AND DEMO_MAX_CONCURRENT_SESSIONS>0 "
                "(credits + concurrency are the primary regulators; "
                "killswitch is the panic button)."
            )
        return self

    # Default JWT secret shipped in the repo; must never survive into a
    # deployed tier. Kept as a module-comparable constant so the validator
    # below and any test can reference the exact literal.
    _DEFAULT_JWT_SECRET: ClassVar[str] = "change-me-to-a-random-string"

    @model_validator(mode="after")
    def _secrets_not_default_in_prod(self) -> Settings:
        """Refuse to boot a deployed tier with placeholder secrets.

        ``jwt_secret`` seeds the derived ``encryption_key`` (see
        ``app.core.crypto``) and signs every access/refresh token, so a
        leaked default is a full auth + at-rest-crypto bypass. The secret
        check therefore fires on *every* non-debug, non-E2E boot rather
        than only on the tiers that happen to set ``SENTRY_ENVIRONMENT``:
        a self-hosted install leaves that variable empty and would
        otherwise come up signing tokens with the value published in the
        repo. The S3 check stays tier-gated (it guards a deployment
        mistake, not a published credential).
        """
        env = (self.sentry_environment or "").lower()
        placeholder_secret = (
            self.jwt_secret == self._DEFAULT_JWT_SECRET or not self.jwt_secret
        )
        if placeholder_secret and not self.debug and not self.e2e_mode:
            raise ValueError(
                "JWT_SECRET must be set to a strong random value "
                "(DEBUG=false). Refusing to start with the placeholder "
                "secret shipped in the repo — it also seeds ENCRYPTION_KEY "
                "for at-rest BYOK crypto."
            )
        if env not in {"production", "staging"}:
            return self
        # S3/MinIO configured but unauthenticated is a silent data-exposure
        # foot-gun: reject an endpoint with no secret key in prod.
        if self.s3_endpoint and not self.s3_secret_key:
            raise ValueError(
                f"S3_SECRET_KEY must be set when S3_ENDPOINT is configured in "
                f"'{env}' environment."
            )
        return self

    @model_validator(mode="after")
    def _s3_internal_requires_public_endpoint(self) -> Settings:
        """Refuse to boot when presigned URLs would point at an internal host.

        SigV4 URLs are host-bound and signed against ``s3_endpoint`` when
        ``s3_public_endpoint`` is empty (see ``app.core.s3``). A bare
        Docker-network hostname like ``minio:9000`` is unreachable from a
        browser, so every logo/avatar/attachment link silently 404s — the
        exact failure of the 2026-07-20 self-hosted smoke. A hostname
        without dots (other than ``localhost``, valid in single-machine
        dev) can only be a container-network name.

        HRP-496: hard-failing there crash-looped the stock self-hosted
        stack (its compose pins ``S3_ENDPOINT=http://minio:9000`` and the
        operator has no reason to also set ``S3_PUBLIC_ENDPOINT``). When
        the operator did declare the instance's public origin via
        ``FRONTEND_URL``, that origin is exactly what the bundled Caddy
        proxies ``/<S3_BUCKET>/*`` from — adopt it and log the
        substitution instead of refusing to boot. With no public origin
        known at all there is still nothing safe to sign against, so the
        fail-fast stays.
        """
        if not self.s3_endpoint or self.s3_public_endpoint:
            return self
        endpoint = self.s3_endpoint
        if "://" not in endpoint:
            # Schemeless "minio:9000": urlsplit would treat "minio" as the
            # scheme and report no hostname — parse it as a netloc instead.
            endpoint = f"//{endpoint}"
        host = urlsplit(endpoint).hostname or ""
        if host and "." not in host and host not in {"localhost", "::1"}:
            derived = self.frontend_url.strip().rstrip("/")
            if derived.startswith(("http://", "https://")):
                logging.getLogger(__name__).warning(
                    "S3_ENDPOINT '%s' is internal-only and S3_PUBLIC_ENDPOINT "
                    "is unset — signing presigned file URLs against "
                    "FRONTEND_URL '%s'. Set S3_PUBLIC_ENDPOINT explicitly if "
                    "storage is proxied from another origin.",
                    self.s3_endpoint,
                    derived,
                )
                self.s3_public_endpoint = derived
                return self
            raise ValueError(
                f"S3_ENDPOINT '{self.s3_endpoint}' is an internal-only "
                "hostname: browsers cannot reach it, so presigned file "
                "URLs (logos, avatars, attachments) would be broken. Set "
                "S3_PUBLIC_ENDPOINT to the public base URL that proxies "
                "to storage (self-hosted: your app domain — the bundled "
                "Caddyfile forwards /<S3_BUCKET>/* to MinIO), or set "
                "FRONTEND_URL to that same origin."
            )
        return self

    @model_validator(mode="after")
    def _warn_when_public_endpoint_repeats_the_bucket(self) -> Settings:
        """Name the shape that 404s every file link (HRP-780).

        ``app.core.s3`` signs path-style URLs — ``<endpoint>/<bucket>/<key>``
        — because the bundled self-hosted proxy matches the bucket as a path
        prefix. A provider that serves buckets as subdomains instead hands
        the operator ``https://<bucket>.<host>``; pasted here, the signed key
        becomes ``<bucket>/<key>`` because storage already resolved the
        bucket from the host, and every report, resume and avatar link opens
        a ``NoSuchKey`` error page — the GF fleet site's broken downloads.

        Only a warning, and never a rewrite: the very same shape is correct
        when the public origin is the instance's own domain proxying
        ``/<bucket>/*`` to storage, which is exactly what a bucket named
        ``hrpulsar`` behind ``https://hrpulsar.com`` looks like. What
        separates the two is whether the value is the app's own origin, so
        that is what this skips.
        """
        endpoint = self.s3_public_endpoint.strip()
        if not endpoint or not self.s3_bucket:
            return self
        host = urlsplit(endpoint).hostname or ""
        if not host.startswith(f"{self.s3_bucket}."):
            return self
        app_origin = self.frontend_url.strip().rstrip("/")
        if app_origin and endpoint.rstrip("/") == app_origin:
            return self  # the self-hosted proxy shape, bucket lives in the path
        logging.getLogger(__name__).warning(
            "S3_PUBLIC_ENDPOINT '%s' starts with the bucket name '%s'. File "
            "links are signed path-style, so if your storage provider "
            "resolves the bucket from the hostname the signed key becomes "
            "'%s/<key>' and every download fails with NoSuchKey — drop the "
            "bucket from S3_PUBLIC_ENDPOINT. Ignore this if the value is an "
            "origin that proxies /%s/* to storage.",
            endpoint,
            self.s3_bucket,
            self.s3_bucket,
            self.s3_bucket,
        )
        return self

    @model_validator(mode="after")
    def _trusted_proxies_fallback(self) -> Settings:
        """Inherit ``demo_trusted_proxies`` when the global list is unset.

        The demo router shipped a trusted-proxy list first (HRP-276 / M5);
        the app-wide ``trusted_proxies`` generalises it. Existing deploys
        that only configured the demo variant keep working without a config
        change.
        """
        if not self.trusted_proxies and self.demo_trusted_proxies:
            self.trusted_proxies = self.demo_trusted_proxies
        return self

    @model_validator(mode="after")
    def _signup_turnstile_required_in_prod(self) -> Settings:
        """Refuse to start a deployed tier with the public moderated
        signup endpoint exposed but no bot-guard secret (HRP-264 — M6
        review-fix).

        Mirrors :func:`_demo_secrets_required_in_prod`. The signup
        endpoint is always on (no master switch), so the validator
        fires whenever ``sentry_environment`` is production/staging
        and ``signup_turnstile_secret`` is empty.
        """
        env = (self.sentry_environment or "").lower()
        if env in {"production", "staging"} and not self.signup_turnstile_secret:
            raise ValueError(
                "SIGNUP_TURNSTILE_SECRET must be set in "
                f"'{env}' environment. Refusing to start with the "
                "moderated /api/signup-request endpoint exposed without "
                "a bot guard."
            )
        return self

    @model_validator(mode="after")
    def _warn_brand_defaults(self) -> Settings:
        """Warn a branded install about stock-brand leftovers (HRP-568).

        A custom BRAND_NAME rebrands email copy, but three adjacent
        surfaces keep the stock identity unless configured alongside it:
        the email-link base (FRONTEND_URL), the sender address
        (EMAIL_FROM — its domain also stamps SMTP Message-IDs), and the
        email header logo (BRAND_LOGO_URL). Warn rather than fail — a
        half-configured staging boot must stay possible, and none of the
        values is strictly required to run.

        The FRONTEND_URL warning respects the documented self-hosted
        fallback (first CORS_ORIGINS entry): it only fires when that
        fallback cannot produce an operator-owned URL — SaaS mode (links
        pin the stock hosted domain) or CORS_ORIGINS left at the
        localhost dev default. Logging from the validator follows the S3
        validator's precedent: at import time only logging's last-resort
        stderr handler exists, which container logs still capture.
        """
        fields = type(self).model_fields
        if self.brand_name == fields["brand_name"].default:
            return self
        log = logging.getLogger(__name__)
        if not self.frontend_url.strip() and (
            self.deployment_mode == "saas"
            or self.cors_origins == fields["cors_origins"].default
        ):
            log.warning(
                "BRAND_NAME is '%s' but FRONTEND_URL is empty — links in "
                "outgoing email fall back to the first CORS_ORIGINS entry "
                "(or the stock hosted domain on SaaS). Set FRONTEND_URL to "
                "this installation's public URL.",
                self.brand_name,
            )
        sender_domain = email_address_domain(self.email_from)
        if sender_domain in ("", email_address_domain(fields["email_from"].default)):
            log.warning(
                "BRAND_NAME is '%s' but EMAIL_FROM ('%s') does not carry a "
                "branded sender address — recipients see the stock identity "
                "in the From header and in derived Message-IDs. Set "
                "EMAIL_FROM to an address on a branded domain.",
                self.brand_name,
                self.email_from,
            )
        if not self.brand_logo_url.strip():
            log.warning(
                "BRAND_NAME is '%s' but BRAND_LOGO_URL is empty — outgoing "
                "email renders the stock header logo. Set BRAND_LOGO_URL "
                "to a branded logo image URL.",
                self.brand_name,
            )
        return self

    @model_validator(mode="after")
    def _public_check_host_into_cors(self) -> Settings:
        """PUBLIC_CHECK_HOST joins CORS_ORIGINS while the check is on (HRP-920).

        ``app.main`` builds the CORS allowlist from ``cors_origins`` alone,
        so the origin is appended here — at the end, so the first-origin
        fallbacks (share links, email deep links) keep pointing at the app.
        Enabled without a host is a misconfiguration, not a silent no-op.
        """
        if not self.public_check_enabled:
            return self
        if not self.public_check_host.strip():
            raise ValueError(
                "PUBLIC_CHECK_HOST is required when PUBLIC_CHECK_ENABLED=true"
            )
        origins = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        if self.public_check_origin not in origins:
            self.cors_origins = ",".join([*origins, self.public_check_origin])
        return self

    @model_validator(mode="after")
    def _public_check_guards(self) -> Settings:
        """The abuse guards of the public check hold or the app does not
        start (HRP-923).

        A typo in PUBLIC_CHECK_RATE_LIMIT would not fail a request: slowapi
        logs it and throttles nothing. And a deployed tier with the check on
        needs its captcha, as the signup form does
        (:func:`_signup_turnstile_required_in_prod`), and both daily cost
        caps - checks and dictated minutes - above 0.
        """
        from limits import parse_many

        for name in ("public_check_rate_limit", "public_check_voice_rate_limit"):
            try:
                parse_many(getattr(self, name))
            except ValueError as exc:
                raise ValueError(
                    f"{name.upper()} is not a rate limit "
                    f"('{getattr(self, name)}'); expected e.g. "
                    "'5/hour;20/day'."
                ) from exc
        env = (self.sentry_environment or "").lower()
        if (
            self.public_check_enabled
            and env in {"production", "staging"}
            and not self.public_check_turnstile_secret
        ):
            raise ValueError(
                "PUBLIC_CHECK_TURNSTILE_SECRET must be set in "
                f"'{env}' environment when PUBLIC_CHECK_ENABLED=true. Refusing "
                "to start with the anonymous process check exposed without "
                "a bot guard."
            )
        if self.public_check_enabled and env in {"production", "staging"}:
            for name in (
                "public_check_daily_limit",
                "public_check_voice_daily_minutes",
            ):
                if getattr(self, name) <= 0:
                    raise ValueError(
                        f"{name.upper()} must be above 0 in '{env}' "
                        "environment when PUBLIC_CHECK_ENABLED=true. Refusing "
                        "to start the anonymous process check without a daily "
                        "cost cap."
                    )
        return self


settings = Settings()
