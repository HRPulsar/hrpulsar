import { api } from "../api";
import { getAvailableLocales } from "../locale";
import { EE_CONTENT_LANGUAGES } from "../locale-ee";

export type ContentLanguage = "en" | "de" | "ru";
/** Core languages the AI may generate content in, offered everywhere.
 * Adding one: widen the ContentLanguage union here and the backend Literal
 * in ai_settings/schemas.py (no DB migration — HRP-480 dropped the CHECK).
 * Not tied to AVAILABLE_LOCALES: the content language is orthogonal to the
 * interface locale, so an en-only UI deployment may still generate AI
 * content in German. */
const CORE_CONTENT_LANGUAGES: ContentLanguage[] = ["en", "de"];

/** The content languages this installation offers (HRP-1249): the core
 * set, plus an enterprise-only language (locale-ee.ts) only where
 * AVAILABLE_LOCALES lists it — the same narrowing getAvailableLocales()
 * applies to the interface, so a Russian white-label installation offers
 * Russian and HRPulsar does not. Mirrors offered_content_languages() on the
 * backend, which rejects saving anything else. */
export function getContentLanguages(): ContentLanguage[] {
  const available = getAvailableLocales();
  return [
    ...CORE_CONTENT_LANGUAGES,
    ...(EE_CONTENT_LANGUAGES.filter((code) =>
      available.includes(code),
    ) as ContentLanguage[]),
  ];
}
export type EffortLevel = "fast" | "balanced" | "thorough" | "custom";
export type LLMProvider = "anthropic" | "openai" | "gemini" | "yandex";

export interface ProviderStatus {
  provider: string;
  label: string;
  configured: boolean;
  source: "global" | "byok" | "local" | null;
  supports_local: boolean;
  /** State of the tenant's stored key, when there is one (HRP-514).
   * `decrypt_failed` → the row exists but its key is unreadable, so
   * generation falls back to the platform key. */
  key_status: "ok" | "decrypt_failed" | null;
  /** HRP-1005: the platform has a key, but this workspace may not use the provider. */
  blocked: boolean;
}

/** HRP-1005: an outside company this workspace's data reaches on platform keys. */
export interface Processor {
  name: string;
  label: string;
}

export interface AISettings {
  id: string;
  tenant_id: string;
  content_language: ContentLanguage;
  effort_level: EffortLevel;
  llm_model: string | null;
  /** HRP-1242: the provider the presets run on; null = the platform default. */
  llm_provider: LLMProvider | null;
  temperature: number;
  max_retries: number;
  company_context: string | null;
  effective_model: string;
  // Not a closed set anymore: discovered/local providers (HRP-465).
  effective_provider: string;
  effective_temperature: number;
  /** HRP-1241: false when the effective model sets its own sampling. */
  effective_temperature_applies: boolean;
  effective_max_retries: number;
  effective_credit_multiplier: number;
  /** HRP-1241: what each preset runs for this workspace. */
  preset_runs: Partial<Record<PresetTier, PresetRun>>;
  created_at: string;
  updated_at: string;
}

export type PresetTier = Exclude<EffortLevel, "custom">;

/** HRP-1241: the model a preset runs for the workspace, after the catalog
 * and processor checks, and whether it takes temperature there. */
export interface PresetRun {
  model: string;
  accepts_temperature: boolean;
}

export interface AllowedModel {
  provider: string;
  model: string;
  label: string;
  credit_multiplier: number;
  /** HRP-1241: false when the model sets its own sampling. */
  accepts_temperature: boolean;
}

export interface EffortPreset {
  name: EffortLevel;
  description: string;
  temperature: number;
  max_retries: number;
  models: Record<LLMProvider, string>;
}

export type AISettingsPatch = Partial<{
  content_language: ContentLanguage;
  effort_level: EffortLevel;
  llm_model: string | null;
  llm_provider: LLMProvider | null;
  temperature: number;
  max_retries: number;
  company_context: string | null;
}>;

const BASE = "/admin/ai-settings";

export const aiSettingsApi = {
  get: () => api.get<AISettings>(BASE),
  update: (patch: AISettingsPatch) => api.patch<AISettings>(BASE, patch),
  reset: () => api.post<AISettings>(`${BASE}/reset`),
  presets: () => api.get<EffortPreset[]>(`${BASE}/presets`),
  models: () => api.get<AllowedModel[]>(`${BASE}/models`),
  providers: () => api.get<ProviderStatus[]>(`${BASE}/providers`),
  processors: () => api.get<Processor[]>(`${BASE}/processors`),
};
