import { MODEL_PROVIDER_HARNESSES, MODEL_PROVIDERS } from './constants.js';
import { PROVIDER_CREDENTIALS_PATH, readManagedCredentialStateSync } from './providerCredentials.js';
import { providerLoginIsConfigured } from './providerLogins.js';

const PROVIDER_CREDENTIALS = {
  codex: ['CODEX_API_KEY', 'OPENAI_API_KEY'],
  claude: ['ANTHROPIC_API_KEY'],
  openrouter: ['OPENROUTER_API_KEY'],
  xai: ['XAI_API_KEY'],
  deepseek: ['DEEPSEEK_API_KEY'],
  magpie: ['MAGPIE_API_KEY'],
};

function hasValue(value) {
  return typeof value === 'string' ? value.trim().length > 0 : Boolean(value);
}

function hasConfiguredFlag(value) {
  if (value === true) return true;
  if (typeof value !== 'string') return false;
  return ['1', 'true', 'yes'].includes(value.trim().toLowerCase());
}

function credentialIsConfigured(env, key) {
  return hasConfiguredFlag(env[`OPEN_KRITT_${key}_CONFIGURED`]) || hasValue(env[key]);
}

// OpenCode has no Claude or Grok Build login to reuse. Claude and xAI therefore
// need an API key; the Codex login is converted for it by the engine.
const OPENCODE_API_KEY_PROVIDERS = new Set(['claude', 'xai']);

function apiKeyIsConfigured(provider, store, env) {
  if (hasValue(store.credentials[provider])) return true;
  if (store.disabledEnvironmentProviders.includes(provider)) return false;
  return PROVIDER_CREDENTIALS[provider].some((key) => credentialIsConfigured(env, key));
}

export function configuredModelProviders({
  env = process.env,
  credentialsPath = PROVIDER_CREDENTIALS_PATH,
  loginOptions,
} = {}) {
  const store = readManagedCredentialStateSync(credentialsPath);
  return MODEL_PROVIDERS.filter(
    (provider) =>
      apiKeyIsConfigured(provider, store, env) || providerLoginIsConfigured(provider, { env, ...loginOptions })
  );
}

// The harnesses that can authenticate with what is configured for a provider.
export function availableHarnesses(provider, { env = process.env, credentialsPath = PROVIDER_CREDENTIALS_PATH } = {}) {
  const harnesses = MODEL_PROVIDER_HARNESSES[provider] || [];
  if (!OPENCODE_API_KEY_PROVIDERS.has(provider)) return [...harnesses];
  const hasApiKey = apiKeyIsConfigured(provider, readManagedCredentialStateSync(credentialsPath), env);
  return harnesses.filter((harness) => harness !== 'opencode' || hasApiKey);
}

export function isModelProviderConfigured(provider, options) {
  return configuredModelProviders(options).includes(provider);
}
