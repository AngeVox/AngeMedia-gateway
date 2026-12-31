import { t } from '../../i18n.js';
import { ApiError } from '../../api.js';
import { el, mount } from '../../components/dom.js';
import { confirmModal } from '../../components/modal.js?v=web-studio-2j';
import { field, input, select, textarea } from '../../components/forms.js';
import {
  getImageEditOperation,
  getImageToImageOperation,
  getTextToImageOperation,
  imageReferenceSpecs,
  auxiliaryReferenceSpecs,
  operationParams,
  requiresPublicReferenceUrl,
} from './operation-capabilities.js';
import { createReferenceUpload } from './reference-upload.js';

import { createReferencePicker } from './reference-picker.js';

const HIDDEN_PARAMS = new Set(['prompt', 'size']);
const ADVANCED_PARAMS = new Set(['negative_prompt', 'seed', 'steps', 'guidance']);

function paramLabel(name) {
  const key = 'generateImage.param.' + name;
  const translated = t(key);
  if (translated !== key) return translated;
  return name.replaceAll('_', ' ');
}

function enumLabel(name, value) {
  const key = 'generateImage.value.' + name + '.' + value;
  const localized = t(key);
  return localized !== key ? localized : String(value);
}

function defaultHelp(name, spec) {
  if (spec?.default === null || spec?.default === undefined || spec?.default === '') return '';
  return t('generateImage.paramDefault').replace('{value}', enumLabel(name, spec.default));
}

function numberAttrs(name, spec) {
  const attrs = {
    name: 'operation_' + name,
    type: 'number',
    class: 'operation-number-control',
    autocomplete: 'off',
    dataset: { operationParam: name },
  };
  if (spec.min !== null && spec.min !== undefined) attrs.min = String(spec.min);
  if (spec.max !== null && spec.max !== undefined) attrs.max = String(spec.max);
  if (spec.default !== null && spec.default !== undefined) attrs.placeholder = String(spec.default);
  if (spec.kind === 'float') attrs.step = '0.1';
  return attrs;
}

function randomSeedValue(spec) {
  const min = Number.isFinite(Number(spec.min)) ? Number(spec.min) : 0;
  const max = Number.isFinite(Number(spec.max)) ? Number(spec.max) : 9999999999;
  return String(Math.floor(Math.random() * (max - min + 1)) + min);
}

function renderNumberControl(name, spec) {
  const control = input(numberAttrs(name, spec));
  if (name !== 'seed') return { node: control, control };
  return {
    node: el('div', { class: 'operation-inline-control' },
      control,
      el('button', {
        type: 'button',
        class: 'btn btn-secondary btn-sm operation-seed-random',
        title: t('generateImage.seedRandom'),
        ariaLabel: t('generateImage.seedRandom'),
        onclick: () => {
          control.value = randomSeedValue(spec);
        },
      }, '↻'),
    ),
    control,
  };
}

function renderEnumControl(name, spec) {
  const values = Array.isArray(spec?.enum_values) ? spec.enum_values : [];
  const control = select([
    { value: '', label: t('generateImage.paramAuto') },
    ...values.map((value) => ({ value: String(value), label: enumLabel(name, value) })),
  ], {
    name: 'operation_' + name,
    dataset: { operationParam: name },
  });
  return { node: control, control };
}

function renderBoolControl(name) {
  const control = select([
    { value: '', label: t('generateImage.paramAuto') },
    { value: 'false', label: t('common.no') },
    { value: 'true', label: t('common.yes') },
  ], {
    name: 'operation_' + name,
    dataset: { operationParam: name },
  });
  return { node: control, control };
}

function renderAspectRatioControl(name, spec) {
  const presets = Array.isArray(spec?.presets) ? spec.presets : [];
  const control = select([
    { value: '', label: t('generateImage.aspectRatioUseSize') },
    ...presets
      .filter((preset) => typeof preset?.value === 'string' && preset.value.trim())
      .map((preset) => ({ value: preset.value, label: preset.label || preset.value })),
  ], {
    name: 'operation_' + name,
    value: '',
    dataset: { operationParam: name },
  });
  return { node: control, control };
}

function renderParamControl(name, spec) {
  if (HIDDEN_PARAMS.has(name)) return null;
  if (spec.kind === 'string') {
    const control = textarea({
      name: 'operation_' + name,
      rows: 3,
      autocomplete: 'off',
      dataset: { operationParam: name },
    });
    return { node: control, control };
  }
  if (spec.kind === 'int' || spec.kind === 'seed' || spec.kind === 'float') {
    return renderNumberControl(name, spec);
  }
  if (spec.kind === 'enum') return renderEnumControl(name, spec);
  if (spec.kind === 'bool') return renderBoolControl(name, spec);
  if (spec.kind === 'aspect_ratio') return renderAspectRatioControl(name, spec);
  return null;
}

function selectedValues(control) {
  if (!control) return [];
  if (control.multiple) {
    return Array.from(control.selectedOptions || []).map((option) => String(option.value || '').trim()).filter(Boolean);
  }
  const value = String(control.value || '').trim();
  return value ? [value] : [];
}

function refLimit(spec) {
  const value = Number(spec?.max_count ?? spec?.max_total ?? 1);
  return Number.isInteger(value) && value > 0 ? value : 1;
}

export function createOperationControls({ target, referenceAssets = [], onOperationChange = null }) {
  let disposed = false;
  let currentModel = null;
  let currentOperationName = 'text_to_image';
  let currentReferenceOperation = 'text_to_image';
  let pickers = [];
  function assetPicker(attrs, accepts) {
    const picker = createReferencePicker({ ...attrs, initial: referenceAssets, accepts });
    pickers.push(picker); return picker;
  }
  function closePickers() { pickers.forEach(p => p.close()); pickers = []; }
  const controls = new Map();
  const refControls = new Map();

  const singleUploadTarget = el('div');
  const multiUploadTarget = el('div');
  const auxiliary = ['mask', 'markup'].map((role) => {
    const target = el('div');
    return { role, target, upload: createReferenceUpload({ target, role }) };
  });
  const singleReferenceUpload = createReferenceUpload({ target: singleUploadTarget });
  const multiReferenceUpload = createReferenceUpload({
    target: multiUploadTarget, multiple: true,
    maxFiles: () => refLimit(imageReferenceSpecs(currentModel, currentReferenceOperation)[0]),
  });
  const uploads = [singleReferenceUpload, multiReferenceUpload, ...auxiliary.map(({ upload }) => upload)];

  function clearUploadState() {
    uploads.forEach(upload => upload.clear());
  }

  function clearControls() {
    currentModel = null;
    currentOperationName = 'text_to_image';
    currentReferenceOperation = 'text_to_image';
    controls.clear();
    refControls.clear(); closePickers();
    clearUploadState();
    target.hidden = true;
    mount(target);
  }

  function render(model, operationName) {
    if (disposed) return;
    controls.clear();
    refControls.clear(); closePickers();
    clearUploadState();
    currentModel = model;
    currentOperationName = operationName;
    if (typeof onOperationChange === 'function') onOperationChange(operationName);

    const fields = [];
    const animationFields = [];
    const advancedFields = [];
    const referenceFields = [];
    const roleGroup = (title, ...nodes) => el('section', { class: 'reference-role' },
      el('h3', { class:'reference-role-title' }, t(title)), ...nodes);
    const hasEdit = Boolean(getImageEditOperation(model));
    if (hasEdit && getTextToImageOperation(model)) {
      const operationControl = select([
        { value: 'text_to_image', label: t('generateImage.operationGenerate') },
        { value: 'image_edit', label: t('generateImage.operationEdit') },
      ], { value: operationName, name: 'operation_mode' });
      operationControl.addEventListener('change', () => {
        const next = operationControl.value;
        if (next === operationName) return;
        if (!hasReferences()) { render(model, next); return; }
        operationControl.value = operationName;
        confirmModal({ title: t('assistantPlan.switchTitle'), message: t('assistantPlan.switchClearsReferences'),
          confirmLabel: t('common.confirm'), cancelLabel: t('common.cancel'),
          onConfirm: () => {
            if (!disposed && target.isConnected && currentModel === model && currentOperationName === operationName) render(model, next);
          } });
      });
      fields.push(field(t('generateImage.operation'), operationControl));
    }

    Object.entries(operationParams(model, operationName)).forEach(([name, spec]) => {
      const rendered = renderParamControl(name, spec || {});
      if (!rendered) return;
      controls.set(name, rendered.control);
      const help = name === 'aspect_ratio' && spec?.allow_with_size !== true
        ? t('generateImage.aspectRatioOverridesSize')
        : defaultHelp(name, spec);
      const group = ADVANCED_PARAMS.has(name) && spec?.required !== true ? advancedFields : fields;
      const node = field(paramLabel(name), rendered.node, { help });
      group.push(node);
      if (['frame_count', 'frame_duration_ms', 'output_compression'].includes(name)) {
        animationFields.push({ name, node, control: rendered.control });
      }
    });

    let referenceOperation = operationName;
    if (operationName === 'text_to_image' && !hasEdit && getImageToImageOperation(model)) {
      referenceOperation = 'image_to_image';
    }
    currentReferenceOperation = referenceOperation;
    const canAnnotate = auxiliaryReferenceSpecs(model, referenceOperation, 'markup').length > 0;
    if (canAnnotate) {
      const original = assetPicker({ name: 'operation_original_asset' });
      refControls.set('imageAsset', original.control);
      referenceFields.push(roleGroup('picker.sourceRole', field(t('generateImage.uploadOriginal'), singleUploadTarget, {
        help: t('generateImage.originalHelp'), className: 'span-2',
      }), original.field(t('generateImage.originalAsset'))));
    }
    const refs = imageReferenceSpecs(model, referenceOperation);
    if (refs.length) referenceFields.push(el('p', { class: 'field-help span-2' }, t('generateImage.queueReferenceHelp')));
    refs.forEach((ref, index) => {
      const limit = refLimit(ref);
      const isMulti = limit > 1;
      const publicUrlOnly = requiresPublicReferenceUrl(ref);

      const assetControl = assetPicker({
        multiple: isMulti,
        name: isMulti ? 'operation_reference_assets_' + index : 'operation_image_asset_' + index,
        dataset: isMulti ? { operationRefAssets: 'reference_images' } : { operationRefAsset: 'image' },
      });
      refControls.set(isMulti ? 'referenceAssets' : 'imageAsset', assetControl.control);
      const uploadTarget = isMulti ? multiUploadTarget : singleUploadTarget;
      const localHelp = publicUrlOnly
        ? t('generateImage.relayLocalReferenceHelp')
        : (isMulti ? t('generateImage.uploadReferencesHelp') : t('generateImage.uploadReferenceHelp'));
      referenceFields.push(roleGroup('picker.imageRole', field(
        isMulti ? t(canAnnotate ? 'generateImage.uploadAdditional' : 'generateImage.uploadReferences') : t('generateImage.uploadReference'),
        uploadTarget,
        { help: localHelp, className: 'span-2' },
      ), assetControl.field(
        isMulti ? t(canAnnotate ? 'generateImage.additionalAssets' : 'generateImage.referenceAssets') : t('generateImage.referenceAsset'),
        { help: publicUrlOnly ? t('generateImage.relayAssetReferenceHelp') : (isMulti ? t('generateImage.referenceAssetsHelp') : t('generateImage.referenceAssetHelp')) },
      )));
    });

    const maskFields = [];
    for (const { role, target: uploadTarget } of auxiliary) {
      if (!auxiliaryReferenceSpecs(model, referenceOperation, role).length) continue;
      const isMarkup = role === 'markup';
      const picker = assetPicker({ name: `operation_${role}_asset` }, isMarkup ? asset => /\.png$/i.test(asset.value) : undefined);
      const control = picker.control;
      refControls.set(`${role}Asset`, control);
      const nodes = [field(t(isMarkup ? 'generateImage.uploadMarkup' : 'generateImage.uploadMask'), uploadTarget, {
        help: t(isMarkup ? 'generateImage.uploadMarkupHelp' : 'generateImage.uploadMaskHelp'), className: 'span-2',
      }), picker.field(t(`generateImage.${role}Asset`), { help: t(`generateImage.${role}AssetHelp`) })];
      const group = roleGroup(isMarkup ? 'picker.markupRole' : 'picker.maskRole', ...nodes);
      if (!isMarkup) maskFields.push(group, ...nodes);
      referenceFields.push(group);
    }

    const formatControl = controls.get('output_format');
    const formats = Array.from(formatControl?.options || [], option => option.value);
    if (formats.includes('gif') || formats.includes('svg')) {
      const gifHint = el('p', { class: 'field-help span-2' }, t('generateImage.gifPreviewHint'));
      const svgHint = formats.includes('svg') ? el('p', { class: 'field-help span-2' }, t('generateImage.svgPreviewHint')) : null;
      fields.push(gifHint);
      if (svgHint) fields.push(svgHint);
      const updateFormat = () => {
        const gif = formatControl.value === 'gif';
        const svg = formatControl.value === 'svg';
        for (const {name, node, control} of animationFields) {
          node.hidden = control.disabled = name === 'output_compression' ? gif || svg : !gif;
        }
        for (const node of maskFields) node.hidden = gif;
        const mask = refControls.get('maskAsset');
        if (mask) mask.disabled = gif;
        const transparent = Array.from(controls.get('background')?.options || [])
          .find(option => option.value === 'transparent');
        if (transparent) {
          transparent.disabled = gif || svg;
          if (transparent.disabled && transparent.selected) transparent.parentElement.value = '';
        }
        gifHint.hidden = !gif;
        if (svgHint) svgHint.hidden = !svg;
      };
      formatControl.addEventListener('change', updateFormat);
      updateFormat();
    }

    if (!fields.length && !advancedFields.length && !referenceFields.length) {
      target.hidden = true;
      mount(target);
      return;
    }
    target.hidden = false;
    mount(target,
      fields.length ? el('div', { class: 'form-grid', dataset: { operationControls: 'true' } }, fields) : null,
      referenceFields.length ? el('details', {
        class: 'list-disclosure',
        open: operationName === 'image_edit'
          || (referenceOperation === operationName && refs.some((ref) => ref.required === true)),
        dataset: { creationReferences: 'true' },
      },
        el('summary', {}, t('creation.references')),
        el('div', { class: 'reference-layout' }, referenceFields),
      ) : null,
      advancedFields.length ? el('details', { class: 'list-disclosure', dataset: { creationAdvanced: 'true' } },
        el('summary', {}, t('creation.advanced')),
        el('p', { class: 'field-help' }, t('creation.advancedHelp')),
        el('div', { class: 'form-grid' }, advancedFields),
      ) : null,
    );
  }

  function sync(model) {
    if (disposed) return;
    clearControls();
    if (getTextToImageOperation(model)) {
      render(model, 'text_to_image');
      return;
    }
    if (getImageEditOperation(model)) {
      render(model, 'image_edit');
    }
  }

  function values() {
    const result = {};
    controls.forEach((control, name) => {
      if (control.disabled) return;
      const value = String(control.value || '').trim();
      if (value) result[name] = value;
    });
    if (currentOperationName === 'image_edit') result.operation = 'edit';

    const asset = selectedValues(refControls.get('imageAsset'))[0];
    if (asset) result.image = asset;
    if (refControls.has('referenceAssets')) {
      const references = selectedValues(refControls.get('referenceAssets'));
      if (references.length) result.reference_images = references;
    }
    for (const { role } of auxiliary) {
      const control = refControls.get(`${role}Asset`);
      const value = control?.disabled ? null : selectedValues(control)[0];
      if (value) result[role] = value;
    }
    return result;
  }

  // Planning needs only the same active roles/counts the form would submit;
  // never call prepare/capture here (those can upload the actual media).
  function referenceContext() {
    const selected = values();
    const roles = {};
    const add = (role, count) => { if (count) roles[role] = count; };
    add('image', Number(!!selected.image) + singleReferenceUpload.pendingCount());
    add('reference_images', (selected.reference_images?.length || 0) + multiReferenceUpload.pendingCount());
    for (const { role, upload } of auxiliary) {
      const control = refControls.get(role + 'Asset');
      if (control && !control.disabled) add(role, Number(!!selected[role]) + upload.pendingCount());
    }
    return { operation: currentOperationName === 'image_edit' || roles.mask || roles.markup ? 'image_edit'
      : roles.image || roles.reference_images ? 'image_to_image' : 'text_to_image', roles };
  }

  function hasReferenceError() {
    return singleReferenceUpload.hasSelectionError() || multiReferenceUpload.hasSelectionError()
      || auxiliary.some(({role, upload}) => {
        const control = refControls.get(role + 'Asset');
        return control && !control.disabled && upload.hasSelectionError();
      });
  }
  function hasReferences() {
    return uploads.some(upload => upload.hasPendingFile() || upload.hasSelectionError())
      || [...refControls.values()].some(control => selectedValues(control).length > 0);
  }

  async function prepare(isActive = () => true) {
    // 所有输入先绑定同一次选择，避免上传期间改变原图与标注的配对。
    const selected = values();
    const required = imageReferenceSpecs(currentModel, currentOperationName).some(ref => ref.required === true);
    if (required && !selected.image && !selected.reference_images?.length
        && !singleReferenceUpload.hasPendingFile() && !multiReferenceUpload.hasPendingFile()) {
      const message = t('generateImage.referenceRequired');
      throw new ApiError(message, { safe: { code: 'image_reference_required', message } });
    }
    const active = auxiliary.filter(({ role }) => refControls.has(`${role}Asset`) && !refControls.get(`${role}Asset`).disabled);
    for (const [key, upload] of [['image', singleReferenceUpload], ...active.map(({ role, upload }) => [role, upload])]) {
      if (selected[key] && upload.hasPendingFile()) {
        throw new ApiError(t('generateImage.singleReferenceConflict'));
      }
    }
    const spec = imageReferenceSpecs(currentModel, currentReferenceOperation)[0];
    const count = (selected.image ? 1 : 0) + singleReferenceUpload.pendingCount()
      + (selected.reference_images?.length || 0) + multiReferenceUpload.pendingCount();
    if (spec && count > refLimit(spec)) {
      throw new ApiError(t('generateImage.uploadTooMany').replace('{count}', String(refLimit(spec))));
    }
    const hasAux = role => Boolean(selected[role] || active.find(item => item.role === role)?.upload.hasPendingFile());
    if (hasAux('markup')) {
      const errorKey = selected.output_format === 'gif' ? 'image_markup_static'
        : hasAux('mask') ? 'image_markup_mask_conflict'
        : !selected.image && !singleReferenceUpload.hasPendingFile() ? 'image_markup_source_required' : '';
      if (errorKey) {
        const message = t(`generateImage.${errorKey}`);
        throw new ApiError(message, { safe: { code: errorKey, message } });
      }
    }
    const captures = [['image', singleReferenceUpload], ['reference_images', multiReferenceUpload],
      ...active.map(({ role, upload }) => [role, upload])]
      .map(([key, upload]) => [key, upload.capture(isActive)]);
    const prepared = {};
    for (const [key, capture] of captures) {
      const value = await capture();
      if (value?.length) prepared[key] = value;
    }
    return Object.keys(prepared).length ? prepared : null;
  }

  function model() {
    return currentModel;
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    clearControls();
    uploads.forEach(upload => upload.dispose());
  }

  return { clear: clearControls, model, prepare, sync, values, referenceContext, hasReferences, hasReferenceError, dispose,
    suspend: () => { pickers.forEach(p => p.close()); uploads.forEach(upload => upload.suspend()); },
    resume: () => uploads.forEach(upload => upload.resume()),
  };
}
