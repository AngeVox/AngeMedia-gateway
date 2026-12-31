import { providerAvailability, providersFromCatalog, modelsFromCatalog } from './capabilities.js';
import { safeText } from './security.js';

const validId = value => typeof value === 'string' && /^[a-z0-9][a-z0-9_.:/-]{0,127}$/.test(value);
const validDigest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);

export function modelSelectionSnapshot(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)
      || Object.keys(value).length !== 2 || !validId(value.catalog_id) || !validDigest(value.catalog_digest)) return null;
  return { catalog_id: value.catalog_id, catalog_digest: value.catalog_digest };
}

// Exact catalog IDs, never aliases, display names or guessed text. Runtime
// configuration is an observation, not a prediction of access, fees or success.
export function catalogModelChoices(catalog) {
  if (!validDigest(catalog?.catalog_digest)) return [];
  const providers = providersFromCatalog(catalog);
  const models = modelsFromCatalog(catalog);
  const seen = new Map();
  for (const model of models) seen.set(model?.id, (seen.get(model?.id) || 0) + 1);
  return models.filter(model => model && seen.get(model.id) === 1 && validId(model.id)
      && ['image', 'video'].includes(model.media_type) && model.selectable === true
      && model.status !== 'reserved' && model.policy?.lifecycle !== 'retired'
      && ['display_name', 'provider_id', 'provider_model'].every(key => typeof model[key] === 'string' && model[key].trim()))
    .map(model => {
      const provider = providers.find(provider => provider.id === model.provider_id);
      return {
        selection: { catalog_id: model.id, catalog_digest: catalog.catalog_digest },
        label: [model.display_name, provider?.display_name || model.provider_id, model.provider_model]
          .map(value => safeText(value, 256)).join(' · '),
        availability: providerAvailability(provider).reasonKey,
        billing: model.policy?.billing,
      };
    });
}
