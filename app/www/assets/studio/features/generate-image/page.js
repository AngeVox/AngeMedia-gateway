import { defaultImageRouteReady, providerAvailability } from '../../lib/capabilities.js';
import { api } from '../../api.js';
import { t } from '../../i18n.js';
import { renderUnconfirmedSubmission } from '../../components/submission-notice.js';
import { button, linkButton } from '../../components/buttons.js';
import { el, mount } from '../../components/dom.js';
import { field, input, select, textarea } from '../../components/forms.js';
import { pageHeader, panel } from '../../components/page.js';
import { applyAssistantPlanPrefill, openAssistantPlanner } from '../../components/assistant-planner.js?v=web-studio-2j';
import { openPromptCopilot } from '../../components/prompt-copilot.js?v=web-studio-2j';
import { confirmModal } from '../../components/modal.js?v=web-studio-2j';
import { toast } from '../../components/toast.js';
import { errorState, loadingState } from '../../components/states.js';
import { safeErrorMessage } from '../../lib/safe-error.js';
import { navigate, createRenderScope, createPendingScope, bindViewResources } from '../../router.js';
import { captureSessionScope } from '../../auth.js';
import { openCreationDraft, restoreControl, scalarControls, restoreScalars } from '../../lib/creation-drafts.js';
import { prepareConnectionEvidence } from '../providers/connection-evidence.js';
import {
  buildCatalogState,
  customProviderOperationModel,
  loadCatalog,
  loadProviders,
  providerOptions,
  selectedImageRoute,
} from './catalog-state.js';
import { operationSupportsSize } from './operation-capabilities.js';
import { createOperationControls } from './operation-controls.js?v=web-studio-2j';
import { createProviderModelControls, providerHelpKeyForMode } from './provider-model-controls.js';
import { buildGenerationPayload } from './payload.js';
import {
  renderResultEmpty,
  renderResultError,
  renderResultLoading,
  renderResultQueued,
} from './result-preview.js';
import { recentImagesPanel } from './recent-jobs.js';
import { filterAccountImageModels, MODELSCOPE_PROVIDER_ID, modelScopeDirectoryMessage } from './modelscope-directory.js';

function buildPage(catalog, customProviders, recent, providerLoadFailed, isViewActive) {
  let submitting = false, draftNeedsReview = false;
  const draftStore = openCreationDraft('image', captureSessionScope());
  const draft = draftStore.read();
  const { catalogModels, catalogProviders } = buildCatalogState(catalog, customProviders);
  const modelScopeProvider = catalogProviders.find(provider => provider.id === MODELSCOPE_PROVIDER_ID);
  const savedDirectory = modelScopeProvider?.runtime?.model_directory;
  let modelDirectory = savedDirectory ? prepareConnectionEvidence(savedDirectory) : null;
  let directoryRefreshing = false;
  let directoryExpiry = null;
  const filterCatalogModels = (models) => filterAccountImageModels(models, modelDirectory);
  const providerSelect = select(providerOptions(catalogProviders, customProviders), { name: 'provider' });
  const modelSelect = select([], { name: 'model' });
  const modelInput = input({ name: 'model', type: 'text', autocomplete: 'off', placeholder: t('generateImage.modelPlaceholder') });
  const sizeSelect = select([], { name: 'size' });
  const customSizeInput = input({
    name: 'custom_size',
    type: 'text',
    autocomplete: 'off',
    placeholder: t('generateImage.customSizePlaceholder'),
    value: '1024x1024',
  });
  const promptInput = textarea({
    name: 'prompt',
    maxLength: 32000,
    placeholder: t('generateImage.promptPlaceholder'),
  });
  const resultPanel = el('div', { class: 'result-frame' });
  const selectionSummary = el('div', { class: 'video-summary-frame' });
  const providerStatus = el('p', { class: providerLoadFailed ? 'error-text' : 'field-help', role: 'status' },
    providerLoadFailed ? t('generateImage.providerLoadFailed') : t('generateImage.providerHelp'),
  );
  const refreshDirectory = button(t('generateImage.modelScopeRefresh'), {
    size: 'sm', variant: 'secondary', onClick: refreshModelDirectory,
  });
  refreshDirectory.hidden = true;
  const configureChannel = linkButton(t('providers.title'), '#/providers', { size: 'sm' });
  const availability = el('div', { class: 'creation-availability' }, providerStatus, configureChannel, refreshDirectory);
  const sizeCapabilityWarning = el('p', { class: 'field-help' }, t('generateImage.sizeCapabilityUnknown'));
  const operationControlsTarget = el('div', { class: 'form-stack', hidden: true, dataset: { operationControlsTarget: 'true' } });
  const submit = button(t('generateImage.submit'), { variant: 'primary' });
  const acknowledgeDraft = button(t('creation.reviewRestored'), { size: 'sm', onClick: () => {
    draftNeedsReview = false; syncProviderStatus();
  } });
  const draftNotice = el('div', { class: 'creation-availability', role: 'status', hidden: true },
    el('p', { class: 'field-help' }, t('creation.draftNeedsReview')), acknowledgeDraft);
  const modelSelectField = field(t('generateImage.model'), modelSelect);
  const modelInputField = field(t('generateImage.routeModel'), modelInput);
  const sizeSelectField = field(t('generateImage.size'), sizeSelect);
  const customSizeField = field(t('generateImage.customSize'), customSizeInput);

  const controls = createProviderModelControls({
    catalogModels,
    filterCatalogModels,
    catalogProviders,
    customProviders,
    providerSelect,
    modelSelect,
    modelInput,
    modelSelectField,
    modelInputField,
    sizeSelect,
    customSizeInput,
    customSizeField,
    sizeCapabilityWarning,
    selectionSummary,
  });
  function currentOperationModel() {
    if (controls.currentCatalogProviderId()) return controls.currentCatalogModel();
    return customProviderOperationModel(controls.currentCustomProvider());
  }

  function syncOperationSizeVisibility(operationName) {
    const model = currentOperationModel();
    const visible = !model || operationSupportsSize(model, operationName);
    sizeSelectField.hidden = !visible;
    if (!visible) {
      customSizeField.hidden = true;
      sizeCapabilityWarning.hidden = true;
      return;
    }
    controls.syncSizeFields();
    sizeCapabilityWarning.hidden = Boolean(model?.size_presets?.length);
  }

  const operationControls = createOperationControls({
    target: operationControlsTarget,
    onOperationChange: (name) => {
      syncOperationSizeVisibility(name);
      syncSubmitLabel();
    },
  });

  function syncOperationControls() {
    const model = currentOperationModel();
    if (!model) {
      sizeSelectField.hidden = false;
      controls.syncSizeFields();
    }
    operationControls.sync(model);
  }

  function canSubmitSelection() {
    if (controls.currentCatalogProviderId()) return Boolean(selectedImageRoute(controls.currentCatalogModel(), null, ''));
    if (providerSelect.value) return providerAvailability(controls.currentCustomProvider()).selectable;
    return Boolean(modelInput.value.trim()) || defaultImageRouteReady(catalog);
  }

  function syncSubmitLabel() {
    if (!submitting) submit.textContent = t(operationControls.values().operation === 'edit'
      ? 'generateImage.operationEdit' : 'generateImage.submit');
  }

  function syncProviderStatus() {
    const mode = controls.currentProviderMode();
    const showProviderLoadFailure = providerLoadFailed && mode !== 'catalog';
    providerStatus.className = showProviderLoadFailure ? 'error-text' : 'field-help';
    const ready = canSubmitSelection();
    const chooseAlternative = !ready && mode === 'default' && [...catalogProviders, ...customProviders]
      .some(provider => providerAvailability(provider).selectable);
    providerStatus.textContent = showProviderLoadFailure ? t(providerHelpKeyForMode(mode, true))
      : ready ? '' : t(chooseAlternative ? 'generateImage.chooseConfiguredProvider' : 'availability.missingConfiguration');
    const showDirectory = modelDirectory && controls.currentCatalogProviderId() === MODELSCOPE_PROVIDER_ID;
    refreshDirectory.hidden = !showDirectory;
    refreshDirectory.disabled = directoryRefreshing || !providerAvailability(modelScopeProvider).selectable;
    refreshDirectory.textContent = t(directoryRefreshing ? 'providers.builtinTesting' : 'generateImage.modelScopeRefresh');
    if (showDirectory && providerAvailability(modelScopeProvider).selectable) {
      providerStatus.textContent = t(modelScopeDirectoryMessage(modelDirectory, ready));
    }
    providerStatus.hidden = !providerStatus.textContent;
    configureChannel.hidden = ready || chooseAlternative || (showDirectory && providerAvailability(modelScopeProvider).selectable);
    availability.hidden = providerStatus.hidden && configureChannel.hidden && refreshDirectory.hidden;
    submit.disabled = submitting || draftNeedsReview || !ready;
    draftNotice.hidden = !draftNeedsReview;
    syncSubmitLabel();
  }

  function syncDirectoryExpiry() {
    clearTimeout(directoryExpiry);
    const remaining = modelDirectory?.deadline - Date.now();
    if (controls.currentCatalogProviderId() !== MODELSCOPE_PROVIDER_ID || !(remaining > 0)) return;
    directoryExpiry = setTimeout(() => {
      if (!resources.isActive()) return;
      controls.syncModelOptions();
      syncModeDependentControls(); acceptedModel = modelSelect.value;
    }, remaining + 1);
  }

  async function refreshModelDirectory() {
    if (!resources.isActive() || directoryRefreshing || refreshDirectory.disabled) return;
    const session = captureSessionScope();
    const scope = createPendingScope(() => resources.isActive() && session());
    directoryRefreshing = true;
    syncProviderStatus();
    try {
      const result = await api.post('/admin/provider-configs/modelscope/test', {});
      if (scope.isActive()) modelDirectory = prepareConnectionEvidence(result?.data);
    } catch (error) {
      if (scope.isActive()) modelDirectory = prepareConnectionEvidence({ status: 'failed', errorCode: error?.safe?.code });
    } finally {
      directoryRefreshing = false;
      if (scope.isActive()) {
        controls.syncModelOptions();
        syncModeDependentControls(); acceptedModel = modelSelect.value;
        syncDirectoryExpiry();
      }
      scope.close();
    }
  }

  function syncModeDependentControls() {
    syncOperationControls();
    syncProviderStatus();
  }

  function assistantFormContext() {
    const catalogModel = controls.currentCatalogProviderId() ? controls.currentCatalogModel() : null;
    return {
      selectedModel: selectedImageRoute(catalogModel, controls.currentCustomProvider(), modelInput.value),
      negativePrompt: operationControls.values().negative_prompt || '',
      referenceContext: operationControls.referenceContext(),
      referencesInvalid: operationControls.hasReferenceError(),
    };
  }

  function openImagePromptCopilot() {
    openPromptCopilot({ promptInput, mediaType: 'image', getFormContext: assistantFormContext });
  }

  function openImageAssistantPlanner() {
    if (operationControls.hasReferenceError()) { toast(t('assistantPlan.fixReference'), 'error'); return; }
    openAssistantPlanner({ promptInput, mediaType: 'image', currentPage: 'generate-image', getFormContext: assistantFormContext });
  }

  async function submitGeneration() {
    if (submitting || draftNeedsReview || !resources.isActive() || !canSubmitSelection()) return;
    const built = buildGenerationPayload({
      promptInput,
      sizeSelect,
      customSizeInput,
      providerSelect,
      modelInput,
      operationValues: operationControls.values(),
      currentCatalogProviderId: controls.currentCatalogProviderId,
      currentCatalogModel: controls.currentCatalogModel,
      currentCustomProvider: controls.currentCustomProvider,
    });
    if (!built) return;

    submitting = true; submit.disabled = true;
    submit.textContent = t('generateImage.generating');
    const isSessionCurrent = captureSessionScope();
    const scope = createPendingScope(() => resources.isActive() && isSessionCurrent());
    try {
      const prepared = await operationControls.prepare(scope.isActive);
      if (!scope.isActive()) return;
      if (prepared?.image) built.payload.image = prepared.image;
      if (Array.isArray(prepared?.reference_images) && prepared.reference_images.length) {
        built.payload.reference_images = [
          ...(Array.isArray(built.payload.reference_images) ? built.payload.reference_images : []),
          ...prepared.reference_images,
        ];
      }
      if (prepared?.mask) built.payload.mask = prepared.mask;
      if (prepared?.markup) built.payload.markup = prepared.markup;
      renderResultLoading(resultPanel);
      const result = await api.post('/admin/jobs/images', built.payload);
      if (scope.isActive()) {
        renderResultQueued(resultPanel, result, built.prompt, recent.reload);
        recent.reload();
      }
    } catch (error) {
      if (scope.isActive()) renderResultError(resultPanel, error);
    } finally {
      const active = resources.isActive() && isSessionCurrent();
      scope.close();
      submitting = false;
      if (active) {
        submit.disabled = draftNeedsReview || !canSubmitSelection();
        syncSubmitLabel();
      }
    }
  }

  function confirmRouteChange(control, previous, changed) {
    const next = control.value;
    if (next === previous) return;
    if (!operationControls.hasReferences()) { changed(); return; }
    // The existing operation rebuild clears its reference controls. Cancel must
    // leave BOTH the prior selection and its locally queued inputs intact.
    control.value = previous;
    confirmModal({ title: t('assistantPlan.switchTitle'), message: t('assistantPlan.switchClearsReferences'),
      confirmLabel: t('common.confirm'), cancelLabel: t('common.cancel'),
      onConfirm: () => {
        if (!resources.isActive() || control.value !== previous ||
            !Array.from(control.options).some(option => option.value === next && !option.disabled)) return;
        control.value = next; changed();
      } });
  }
  let acceptedProvider, acceptedModel;
  providerSelect.addEventListener('change', () => confirmRouteChange(providerSelect, acceptedProvider, () => {
    controls.syncModelOptions(true);
    syncModeDependentControls();
    syncDirectoryExpiry();
    acceptedProvider = providerSelect.value; acceptedModel = modelSelect.value;
  }));
  modelSelect.addEventListener('change', () => confirmRouteChange(modelSelect, acceptedModel, () => {
    controls.handleModelChange();
    syncModeDependentControls();
    acceptedModel = modelSelect.value;
  }));
  modelInput.addEventListener('input', syncProviderStatus);
  sizeSelect.addEventListener('change', controls.syncSizeFields);
  submit.addEventListener('click', submitGeneration);
  controls.syncModelOptions(true);
  syncModeDependentControls();
  if (draft) {
    promptInput.value = draft.prompt;
    let valid = restoreControl(providerSelect, draft.provider);
    controls.syncModelOptions(true);
    if (controls.currentCatalogProviderId()) {
      valid = restoreControl(modelSelect, draft.model) && valid;
      if (draft.upstream !== controls.currentCatalogModel()?.provider_model) valid = false;
      controls.handleModelChange();
    } else {
      valid = restoreControl(modelInput, draft.modelInput) && valid;
      if (controls.currentCustomProvider() && draft.upstream !==
          (modelInput.value.trim() || controls.currentCustomProvider()?.default_model || '')) valid = false;
    }
    syncModeDependentControls();
    const mode = operationControlsTarget.querySelector('[name="operation_mode"]');
    if (draft.mode) {
      const restored = restoreControl(mode, draft.mode);
      valid = restored && valid;
      if (restored) mode.dispatchEvent(new Event('change'));
    }
    valid = restoreControl(sizeSelect, draft.size) && valid;
    valid = restoreControl(customSizeInput, draft.customSize) && valid;
    controls.syncSizeFields();
    valid = restoreScalars(operationControlsTarget.querySelectorAll('[data-operation-param]'), draft.parameters) && valid;
    draftNeedsReview = !valid || draft.needsReview;
    syncProviderStatus();
  }
  acceptedProvider = providerSelect.value; acceptedModel = modelSelect.value;
  renderResultEmpty(resultPanel);
  applyAssistantPlanPrefill(promptInput, 'image');

  function saveDraft() {
    draftStore.save({ prompt: promptInput.value, provider: providerSelect.value,
      model: controls.currentCatalogProviderId() ? modelSelect.value : undefined,
      upstream: controls.currentCatalogProviderId() ? controls.currentCatalogModel()?.provider_model :
        (controls.currentCustomProvider() ? modelInput.value.trim() || controls.currentCustomProvider()?.default_model || '' : undefined),
      modelInput: modelInput.value, size: sizeSelect.value, customSize: customSizeInput.value,
      mode: operationControlsTarget.querySelector('[name="operation_mode"]')?.value,
      parameters: scalarControls(operationControlsTarget.querySelectorAll('[data-operation-param]')),
      needsReview: draftNeedsReview || operationControls.hasReferences() });
  }

  const resources = bindViewResources(() => isViewActive() && operationControlsTarget.isConnected && resultPanel.isConnected, {
    dispose: () => {
      saveDraft();
      clearTimeout(directoryExpiry);
      operationControls.dispose();
    },
    suspend: () => {
      clearTimeout(directoryExpiry);
      operationControls.suspend();
      if (submitting) renderUnconfirmedSubmission(resultPanel);
    },
    resume: () => {
      operationControls.resume();
      if (controls.currentCatalogProviderId() === MODELSCOPE_PROVIDER_ID) {
        controls.syncModelOptions();
        syncModeDependentControls(); acceptedModel = modelSelect.value;
        syncDirectoryExpiry();
      } else {
        syncProviderStatus();
      }
      syncSubmitLabel();
    },
  });

  return [
    pageHeader({
      title: t('generateImage.title'),
      actions: [
        button(t('generateImage.videoWipAction'), { onClick: () => navigate('#/generate/video') }),
      ],
    }),
    el('div', { class: 'generate-grid' },
      panel({ className: 'creator-panel' },
        el('div', { class: 'panel-body form-stack' },
          field(t('generateImage.prompt'), promptInput, { className: 'span-2' }),
          el('div', { class: 'form-grid' },
            field(t('generateImage.provider'), providerSelect),
            modelSelectField,
            modelInputField,
            sizeSelectField,
            customSizeField,
          ),
          sizeCapabilityWarning,
          operationControlsTarget,
          availability,
          draftNotice,
          el('div', { class: 'action-row creator-actions' },
            button(t('generateImage.promptCopilotAction'), {
              onClick: openImagePromptCopilot,
            }),
            button(t('generateImage.routeAdviceAction'), {
              onClick: openImageAssistantPlanner,
            }),
            submit,
          ),
        ),
      ),
      panel({ title: t('generateImage.preview'), className: 'preview-panel' },
        el('div', { class: 'panel-body' },
          selectionSummary,
          resultPanel,
        ),
      ),
    ),
    recent.node,
  ];
}

export async function render() {
  const content = document.getElementById('content');
  const scope = createRenderScope(content);
  mount(content, loadingState(t('common.loading')));

  try {
    const catalog = await loadCatalog();
    if (!scope.isActive()) return;
    let customProviders = [];
    let providerLoadFailed = false;
    try {
      customProviders = await loadProviders();
    } catch (_) {
      providerLoadFailed = true;
    }
    if (!scope.isActive()) return;
    const session = captureSessionScope();
    const recent = recentImagesPanel(() => scope.isActive() && session());
    mount(content, buildPage(catalog, customProviders, recent, providerLoadFailed, scope.isActive));
    recent.reload();
  } catch (error) {
    if (!scope.isActive()) return;
    mount(content,
      pageHeader({ kicker: t('generateImage.kicker'), title: t('generateImage.title'), subtitle: t('generateImage.subtitle') }),
      errorState(t('generateImage.catalogError'), safeErrorMessage(error, t('generateImage.catalogError'))),
    );
  }
}
