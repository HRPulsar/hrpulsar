import type {
  AISettings,
  AISettingsPatch,
  AllowedModel,
  EffortLevel,
  EffortPreset,
  LLMProvider,
  PresetTier,
  ProviderStatus,
} from "@/lib/api/ai-settings";

export type AISettingsFormState = {
  content_language: AISettings["content_language"];
  effort_level: EffortLevel;
  llm_model: string | null;
  llm_provider: LLMProvider | null;
  temperature: number;
  max_retries: number;
  company_context: string;
};

export function settingsToForm(s: AISettings): AISettingsFormState {
  return {
    content_language: s.content_language,
    effort_level: s.effort_level,
    llm_model: s.llm_model,
    llm_provider: s.llm_provider,
    temperature: s.temperature,
    max_retries: s.max_retries,
    company_context: s.company_context ?? "",
  };
}

/** Form after a preset card is picked. A preset runs its own model, so the
 * custom pick is dropped — kept, it stayed stored and read as the
 * workspace's model (HRP-1240). */
export function withPreset(
  form: AISettingsFormState,
  name: EffortLevel,
): AISettingsFormState {
  return {
    ...form,
    effort_level: name,
    ...(name !== "custom" ? { llm_model: null } : {}),
  };
}

/** HRP-1242: form after a provider is picked. The presets run it, and a
 * model of another provider is dropped — kept, it would win over the pick.
 * Picking the saved provider again restores the saved provider — not a pin
 * the first pick dropped: the model field shows that, and saving drops it.
 * A provider with no preset models (a local server) only filters the model
 * list: the form stays as it is. */
export function withProvider(
  form: AISettingsFormState,
  provider: string,
  models: AllowedModel[],
  presets: EffortPreset[],
  settings: AISettings,
): AISettingsFormState {
  if (!presets.some((p) => provider in p.models)) return form;
  // The saved pin counts too: a dated snapshot is missing from the
  // family-deduped list.
  const keepsModel =
    models.some((m) => m.provider === provider && m.model === form.llm_model) ||
    (form.llm_model === settings.llm_model &&
      settings.effective_provider === provider);
  const saved = settings.llm_provider ?? settings.effective_provider;
  return {
    ...form,
    llm_provider:
      provider === saved ? settings.llm_provider : (provider as LLMProvider),
    ...(form.llm_model && !keepsModel ? { llm_model: null } : {}),
  };
}

/** HRP-1242: the provider the dropdown shows — a pinned model's (the pin
 * wins), else the form's pick while the workspace can use it, else what the
 * saved settings really run (a pick that lost its key gives way to the
 * platform default on the server). */
export function shownProvider(
  form: AISettingsFormState,
  settings: AISettings,
  providers: ProviderStatus[],
  models: AllowedModel[],
): string {
  const pinned = models.find((m) => m.model === form.llm_model)?.provider;
  if (form.llm_model && pinned) return pinned;
  const picked = form.llm_provider;
  return picked && providers.some((p) => p.provider === picked && p.configured)
    ? picked
    : settings.effective_provider;
}

export function buildPatchDiff(
  base: AISettingsFormState,
  next: AISettingsFormState,
): AISettingsPatch {
  const patch: AISettingsPatch = {};
  if (base.content_language !== next.content_language) {
    patch.content_language = next.content_language;
  }
  if (base.effort_level !== next.effort_level) {
    patch.effort_level = next.effort_level;
  }
  if ((base.llm_model ?? null) !== (next.llm_model ?? null)) {
    patch.llm_model = next.llm_model;
  }
  if ((base.llm_provider ?? null) !== (next.llm_provider ?? null)) {
    patch.llm_provider = next.llm_provider;
  }
  if (base.temperature !== next.temperature) {
    patch.temperature = next.temperature;
  }
  if (base.max_retries !== next.max_retries) {
    patch.max_retries = next.max_retries;
  }
  if ((base.company_context || "") !== (next.company_context || "")) {
    patch.company_context =
      next.company_context.trim() === "" ? null : next.company_context;
  }
  return patch;
}

export function isFormValid(form: AISettingsFormState): boolean {
  if (form.temperature < 0 || form.temperature > 1) return false;
  if (
    !Number.isInteger(form.max_retries) ||
    form.max_retries < 1 ||
    form.max_retries > 10
  )
    return false;
  if (form.company_context.length > 2000) return false;
  return true;
}

export function roundUpTenth(value: number): number {
  return Math.ceil(value * 10) / 10;
}

/**
 * Providers whose stored BYOK key no longer decrypts (HRP-543).
 *
 * The backend has reported `key_status` since HRP-514, but nothing read
 * it: a provider whose key became unreadable (an `ENCRYPTION_KEY` rotated
 * without re-encrypting, say) silently fell back to the platform key — or,
 * with no platform key, went `configured: false` and disappeared from the
 * page altogether. Selecting on the status instead of on `configured`
 * keeps the broken provider visible so the operator can re-issue the key.
 */
export function brokenKeyProviders(
  providers: ProviderStatus[],
): ProviderStatus[] {
  return providers.filter((p) => p.key_status === "decrypt_failed");
}

/** HRP-1005: providers the picker shows — usable ones, and blocked ones
 * (visible but not selectable, so the admin sees why they are missing). */
export function selectableProviders(
  providers: ProviderStatus[],
): ProviderStatus[] {
  return providers.filter((p) => p.configured || p.blocked);
}

/** HRP-1005: the pinned model is not the one really used — the processor
 * list or the catalog replaced it. */
export function modelSubstituted(s: AISettings): boolean {
  return s.llm_model !== null && s.effective_model !== s.llm_model;
}

/** The tier whose model runs when nothing is picked: the custom tier
 * without a pick runs balanced, as the backend does. */
function runTier(form: AISettingsFormState): PresetTier {
  return form.effort_level === "custom" ? "balanced" : form.effort_level;
}

function providerMatchesSaved(
  form: AISettingsFormState,
  settings: AISettings,
): boolean {
  return (form.llm_provider ?? null) === (settings.llm_provider ?? null);
}

/** The form still holds the saved tier, model and provider — the server's
 * resolved answers (effective model, its temperature) are exact for it. */
function matchesSaved(form: AISettingsFormState, settings: AISettings): boolean {
  return (
    form.effort_level === settings.effort_level &&
    (form.llm_model ?? null) === (settings.llm_model ?? null) &&
    providerMatchesSaved(form, settings)
  );
}

/** The model the form's tier runs with nothing picked: the server's answer
 * for the saved provider; for a provider just picked (HRP-1242), that
 * provider's preset model until the save brings the server's answer. */
function tierModel(
  form: AISettingsFormState,
  settings: AISettings,
  presets: EffortPreset[],
): string | null {
  const tier = runTier(form);
  if (providerMatchesSaved(form, settings)) {
    return settings.preset_runs[tier]?.model ?? null;
  }
  const provider = form.llm_provider ?? settings.effective_provider;
  return (
    presets.find((p) => p.name === tier)?.models[provider as LLMProvider] ??
    null
  );
}

/** Credit multiplier of the run the form would make: on the saved tier and
 * model the server's billed value (a pinned dated snapshot is missing from
 * the family-deduped /models list), else the /models entry of the run model,
 * 1.0 for a model the list does not price. */
export function formMultiplier(
  form: AISettingsFormState,
  settings: AISettings,
  models: AllowedModel[],
  presets: EffortPreset[],
): number {
  if (matchesSaved(form, settings)) return settings.effective_credit_multiplier;
  const run = formRunModel(form, settings, presets);
  return models.find((m) => m.model === run)?.credit_multiplier ?? 1.0;
}

/** The model a run would use with the form as it stands: on the saved tier
 * and model, the server's effective model (catalog and processor fallbacks
 * included); else the stored pick (it wins on any tier, as on the backend —
 * picking a preset clears it), else what the tier runs for this workspace
 * (HRP-1241: `preset_runs`, not the provider filter). */
export function formRunModel(
  form: AISettingsFormState,
  settings: AISettings,
  presets: EffortPreset[],
): string | null {
  if (matchesSaved(form, settings)) return settings.effective_model;
  return form.llm_model || tierModel(form, settings, presets);
}

/** HRP-1241: whether a model takes `temperature`, per the /models list. A
 * model the list does not know is assumed to take it. */
export function modelTakesTemperature(
  models: AllowedModel[],
  model: string | null | undefined,
): boolean {
  return models.find((m) => m.model === model)?.accepts_temperature ?? true;
}

/** HRP-1241: whether the slider's temperature reaches the model the form
 * would run. On the saved tier and model the server's answer is exact (its
 * dispatch target, catalog fallback included); a tier picked in the form
 * takes what that tier runs for the workspace; only a model just picked
 * falls back to the /models list. */
export function formTemperatureApplies(
  form: AISettingsFormState,
  settings: AISettings,
  models: AllowedModel[],
  presets: EffortPreset[],
): boolean {
  if (matchesSaved(form, settings)) return settings.effective_temperature_applies;
  if (form.llm_model) return modelTakesTemperature(models, form.llm_model);
  if (!providerMatchesSaved(form, settings)) {
    return modelTakesTemperature(models, tierModel(form, settings, presets));
  }
  return settings.preset_runs[runTier(form)]?.accepts_temperature ?? true;
}

/** HRP-1241: whether a preset card's temperature line applies. The card
 * shows the filtered provider's model and follows it; with no model to show
 * (a local-server filter) it says what the tier really runs. */
export function presetCardTakesTemperature(
  models: AllowedModel[],
  settings: AISettings,
  tier: PresetTier,
  shownModel: string | undefined,
): boolean {
  return shownModel
    ? modelTakesTemperature(models, shownModel)
    : (settings.preset_runs[tier]?.accepts_temperature ?? true);
}
