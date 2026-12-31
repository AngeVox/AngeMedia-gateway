import { t } from '../../i18n.js';
import { validateCustomSize } from '../../lib/capabilities.js';
import { replaceOptions } from './catalog-state.js';
import { sizeOptionsForModel, supportsCustomSize } from './operation-capabilities.js';

function imageSizeOptions(model) {
  return sizeOptionsForModel(model).map((option) => option.value === 'auto'
    ? { ...option, label: t('generateImage.paramAuto') }
    : option.value === 'custom' ? { ...option, label: t('generateImage.customSize') } : option);
}

export function syncSizeFields(sizeSelect, customSizeInput, customSizeField, model = null) {
  const customSupported = supportsCustomSize(model);
  customSizeField.hidden = !customSupported || sizeSelect.value !== 'custom';
  customSizeInput.hidden = customSizeField.hidden;
}

export function syncSizeOptions({
  sizeSelect,
  customSizeInput,
  customSizeField,
  sizeCapabilityWarning,
  catalogProviderId,
  customProvider,
  model,
}) {
  const options = imageSizeOptions(model);
  replaceOptions(sizeSelect, options);
  const presetValues = options
    .map((item) => item.value)
    .filter((value) => value && value !== 'custom');
  sizeSelect.value = presetValues[0] || 'custom';
  if (catalogProviderId) {
    sizeCapabilityWarning.textContent = t('generateImage.sizeCapabilityCatalogUnknown');
    sizeCapabilityWarning.hidden = presetValues.length > 0;
  } else if (customProvider) {
    sizeCapabilityWarning.textContent = t('generateImage.sizeCapabilityCustomUnknown');
    sizeCapabilityWarning.hidden = false;
  } else {
    sizeCapabilityWarning.textContent = t('generateImage.sizeCapabilityDefaultHint');
    sizeCapabilityWarning.hidden = false;
  }
  syncSizeFields(sizeSelect, customSizeInput, customSizeField, model);
}

export function selectedSize(sizeSelect, customSizeInput, model = null) {
  let size = sizeSelect.value || 'custom';
  if (size !== 'custom') {
    return { ok: true, value: size };
  }

  const validation = validateCustomSize(customSizeInput.value, model?.size);
  if (!validation.ok) {
    return validation;
  }
  size = validation.value;
  return { ok: true, value: size };
}
