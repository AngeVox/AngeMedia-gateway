import { api } from '../api.js';
import { button } from './buttons.js';
import { copyTextButton } from './clipboard.js';
import { el } from './dom.js';
import { t, getLanguage } from '../i18n.js';
import { safeErrorMessage } from '../lib/safe-error.js';
import { toast } from './toast.js';
import { navigate } from '../router.js';
import { openAssistantSettings } from './assistant-settings.js?v=web-studio-2j';
import { createModal } from './modal.js?v=web-studio-2j';

const APPLY_KEY = 'studio_assistant_plan_apply';

function displayLanguage() {
  return getLanguage().startsWith('zh') ? 'zh' : 'en';
}

function targetHash(targetPage) {
  if (targetPage === 'generate-video') return '#/generate/video';
  return '#/generate/image';
}

function mediaTypeForPage(targetPage) {
  return targetPage === 'generate-video' ? 'video' : 'image';
}

function currentPagePromptInput(targetMediaType) {
  const expectedHash = targetMediaType === 'video' ? '#/generate/video' : '#/generate/image';
  if ((location.hash || '#/dashboard') !== expectedHash) return null;
  return document.querySelector('textarea[name="prompt"]');
}

function statusLabel(result) {
  const status = result.assistant_status || {};
  if (status.mode === 'config_error') return t('assistantPlan.configErrorMode');
  if (status.llm_used) return t('assistantPlan.llmMode');
  if (status.llm_configured && status.llm_enabled) return t('assistantPlan.localModeLlmAvailable');
  return t('assistantPlan.localMode');
}

function textBlock(className, value, fallback = '-') {
  return el('div', { class: className }, value || fallback);
}

function renderSteps(items) {
  const steps = Array.isArray(items) ? items.filter(Boolean) : [];
  if (!steps.length) return el('p', { class: 'card-subtitle' }, t('assistantPlan.noSteps'));
  return el('ol', { class: 'assistant-plan-steps' }, steps.map((item) => el('li', {}, item)));
}

function applyPlan({ result, promptInput, sourceMediaType, close, isCurrentDraft }) {
  if (result.can_apply === false) return;
  if (!isCurrentDraft()) { toast(t('promptCopilot.formChanged'), 'error'); return; }
  const prompt = result.prompt?.model_prompt_en || '';
  if (!prompt) {
    toast(t('assistantPlan.noPrompt'), 'error');
    return;
  }
  const targetPage = result.route?.target_page || 'generate-image';
  const targetMediaType = mediaTypeForPage(targetPage);
  if (promptInput && sourceMediaType !== targetMediaType) { toast(t('promptCopilot.formChanged'), 'error'); return; }
  const directInput = (promptInput?.isConnected && sourceMediaType === targetMediaType) ?
    promptInput :
    currentPagePromptInput(targetMediaType);
  if (directInput) {
    directInput.value = prompt;
    directInput.dispatchEvent(new Event('input', { bubbles: true }));
    toast(t('assistantPlan.applied'), 'success');
    close();
    directInput.focus();
    return;
  }
  try { sessionStorage.setItem('studio_assistant_plan_apply', JSON.stringify({
    prompt,
    media_type: targetMediaType,
    target_page: targetPage,
    created_at: Date.now(),
  })); } catch (_) { toast(t('assistantPlan.applyError'), 'error'); return; }
  close();
  const hash = targetHash(targetPage);
  if ((location.hash || '#/dashboard') === hash) {
    window.dispatchEvent(new HashChangeEvent('hashchange'));
  } else {
    navigate(hash);
  }
}

function renderPlan({ overlay, result, promptInput, sourceMediaType, close, editRequest, isActive, isCurrentDraft, source, form }) {
  const body = overlay.querySelector('[data-assistant-plan-body]');
  body.textContent = '';
  const warnings = Array.isArray(result.warnings) ? result.warnings.filter(item => typeof item === 'string' && item.trim()) : [];
  const allowed = result.can_apply !== false && typeof result.prompt?.model_prompt_en === 'string' && !!result.prompt.model_prompt_en.trim();
  if (!allowed) warnings.unshift(t('promptCopilot.notApplicable'));
  const referenceCount = Object.values(form.referenceContext?.roles || {}).reduce((total, count) => total + count, 0);
  const display = result.prompt?.user_display_prompt || (displayLanguage() === 'zh' ? result.prompt?.user_display_prompt_zh : '');
  body.append(...[
    el('div', { class: 'assistant-plan-summary' },
      el('span', {}, statusLabel(result)),
      el('span', {}, t(result.media_type === 'video' ? 'jobDisplay.media.video' : 'jobDisplay.media.image')),
      el('span', {}, t('assistantPlan.noAutoGenerate')),
    ),
    form.referenceContext ? el('p', { class: 'field-help' }, t('assistantPlan.referenceScope').replace('{count}', String(referenceCount))) : null,
    warnings.length ? el('section', { class: 'prompt-copilot-warning' },
      el('strong', {}, t('promptCopilot.warnings')),
      el('ul', {}, warnings.map(item => el('li', {}, item)))) : null,
    el('div', { class: 'assistant-plan-grid' },
      el('section', { class: 'assistant-plan-section assistant-plan-section-wide' },
        el('h3', {}, t('assistantPlan.message')),
        textBlock('prompt-copilot-text', result.assistant_message),
      ),
      el('section', { class: 'assistant-plan-section' },
        el('h3', {}, t('assistantPlan.route')),
        textBlock('prompt-copilot-text', result.route?.reason || result.route?.reason_zh),
        ...(result.route?.selection_source === 'user' ? [
          textBlock('field-help', `${t('assistantPlan.selectedModel')}: ${result.route.model} (${result.route.provider})`),
        ] : []),
        ...(result.route?.model && !result.route.selection_source ? [
          textBlock('field-help', [result.route.provider, result.route.model].filter(Boolean).join(' · ')),
        ] : []),
        ...(result.route?.recommendation ? [
          textBlock('field-help', `${t('assistantPlan.modelSuggestion')}: ${result.route.recommendation.model} (${result.route.recommendation.provider})`),
        ] : []),
      ),
      el('section', { class: 'assistant-plan-section' },
        el('h3', {}, t('assistantPlan.steps')),
        renderSteps(result.work_steps),
      ),
      !allowed && source ? el('section', { class: 'assistant-plan-section assistant-plan-section-wide' },
        el('h3', {}, t('promptCopilot.original')),
        textBlock('prompt-copilot-text', source)) : null,
      form.negativePrompt ? el('section', { class: 'assistant-plan-section assistant-plan-section-wide' },
        el('h3', {}, t('promptCopilot.originalNegative')),
        textBlock('prompt-copilot-text', form.negativePrompt)) : null,
      display && display !== result.prompt?.model_prompt_en ? el('section', { class: 'assistant-plan-section' },
        el('h3', {}, t('promptCopilot.preview')),
        textBlock('prompt-copilot-text', display),
      ) : null,
      el('section', { class: 'assistant-plan-section assistant-plan-section-wide' },
        el('h3', {}, t(allowed ? 'assistantPlan.englishPrompt' : 'promptCopilot.reviewDraft')),
        textBlock('prompt-copilot-code', result.prompt?.model_prompt_en),
      ),
    ),
  ].filter(Boolean));

  const footer = overlay.querySelector('[data-assistant-plan-footer]');
  footer.textContent = '';
  const actionLabel = result.media_type === 'video' ? t('assistantPlan.applyToVideo') : t('assistantPlan.applyToImage');
  footer.append(
    button(t('assistantPlan.editRequest'), { onClick: editRequest }),
    copyTextButton(allowed ? result.prompt?.model_prompt_en : '', { label: t('assistantPlan.copyEnglish'), isActive: () => isActive() && isCurrentDraft() }),
    button(actionLabel, {
      variant: 'primary',
      disabled: !allowed,
      onClick: () => { if (isActive()) applyPlan({ result, promptInput, sourceMediaType, close, isCurrentDraft }); },
    }),
  );
}

export function openAssistantPlanner({ initialMessage = '', currentPage = '', promptInput = null, mediaType = 'auto', selectedModel = '', getFormContext = () => ({ selectedModel }) } = {}) {
  const existing = document.querySelector('.assistant-plan-layer');
  if (existing) { existing.querySelector('textarea')?.focus(); return; }
  const modal = createModal({ title: t('assistantPlan.title'), className: 'assistant-plan-modal', layerClassName: 'assistant-plan-layer' });
  const { overlay, close } = modal;
  const original = promptInput?.value || '';
  const messageInput = el('textarea', {
    class: 'assistant-plan-input',
    maxLength: 4000,
    rows: 4,
    value: initialMessage || (original.trim().length <= 4000 ? original.trim() : ''),
    placeholder: t('assistantPlan.placeholder'),
    ariaLabel: t('assistantPlan.inputLabel'),
  });
  const body = el('div', { class: 'assistant-plan-body', tabIndex: -1, dataset: { assistantPlanBody: 'true' } },
    original.trim().length > 4000 ? el('p', { class: 'field-help' }, t('assistantPlan.longOriginal')) : null);
  const submit = button(t('assistantPlan.request'), { variant: 'primary' });
  const footer = el('div', { class: 'action-row assistant-plan-actions', dataset: { assistantPlanFooter: 'true' } }, submit);
  const requestLabel = el('label', { class: 'field-label', htmlFor: 'assistant-plan-request' }, t('assistantPlan.inputLabel'));
  messageInput.id = 'assistant-plan-request';
  let reviewing = false;
  function editRequest() {
    reviewing = false;
    modal.body.classList.remove('is-review');
    requestLabel.hidden = messageInput.hidden = false;
    body.replaceChildren(); footer.replaceChildren(submit); messageInput.focus();
  }

  async function requestPlan() {
    if (!modal.isActive() || reviewing || submit.disabled) return;
    const message = messageInput.value.trim();
    const source = promptInput?.value || '';
    const form = getFormContext();
    const isCurrentDraft = () => (!promptInput || (promptInput.isConnected && promptInput.value === source))
      && JSON.stringify(getFormContext()) === JSON.stringify(form);
    if (form.referencesInvalid) { toast(t('assistantPlan.fixReference'), 'error'); return; }
    if (message.length > 4000 || form.negativePrompt?.length > 1000 || source.length > 32000) {
      toast(t('promptCopilot.requestTooLong'), 'error'); return;
    }
    if (!message) {
      toast(t('assistantPlan.messageRequired'), 'error');
      messageInput.focus();
      return;
    }
    submit.disabled = true; messageInput.readOnly = true;
    submit.textContent = t('assistantPlan.loading');
    body.textContent = '';
    body.appendChild(el('p', { class: 'card-subtitle' }, t('assistantPlan.loading')));
    try {
      const result = await api.post('/assistant/plan', {
        message,
        media_type: mediaType,
        language: displayLanguage(),
        target_prompt_language: 'en',
        ...(form.referenceContext ? { reference_context: form.referenceContext } : {}),
        ...(form.negativePrompt ? { negative_prompt: form.negativePrompt } : {}),
        context: {
          current_page: currentPage,
          ...(form.selectedModel ? { selected_model: form.selectedModel } : {}),
          current_prompt: source,
        },
      });
      if (!modal.isActive()) return;
      if (!isCurrentDraft()) {
        body.replaceChildren(el('p', { class: 'field-help', role: 'status' }, t('promptCopilot.formChanged')));
        return;
      }
      reviewing = true; requestLabel.hidden = messageInput.hidden = true;
      modal.body.classList.add('is-review');
      renderPlan({ overlay, result, promptInput, sourceMediaType: mediaType, close, editRequest,
        isActive: () => modal.isActive() && reviewing, isCurrentDraft, source, form });
      body.scrollTop = 0; body.focus();
    } catch (error) {
      if (!modal.isActive()) return;
      body.textContent = '';
      body.appendChild(el('div', { class: 'diagnostic-card' },
        el('p', { class: 'card-title' }, t('assistantPlan.error')),
        el('p', { class: 'card-subtitle' }, safeErrorMessage(error, t('assistantPlan.error'))),
      ));
    } finally {
      if (modal.isActive()) { messageInput.readOnly = false; submit.disabled = false; submit.textContent = t('assistantPlan.request'); }
    }
  }

  submit.addEventListener('click', requestPlan);

  modal.body.append(
    el('div', { class: 'prompt-copilot-header' },
      el('div', {},
        el('p', { class: 'kicker' }, t('assistantSettings.kicker')),
        el('h2', {}, t('assistantPlan.title')),
      ),
      el('div', { class: 'action-row' }, button(t('assistantPlan.settings'), { onClick: openAssistantSettings }),
        button(t('assistantPlan.close'), { onClick: close })),
    ),
    el('p', { class: 'modal-copy' }, t('assistantPlan.copy')),
    requestLabel,
    messageInput,
    body,
    footer,
  );
  modal.show(messageInput);
}

export function applyAssistantPlanPrefill(promptInput, mediaType) {
  let payload = null;
  try {
    payload = JSON.parse(sessionStorage.getItem(APPLY_KEY) || 'null');
  } catch (_) {
    payload = null;
  }
  if (!payload || payload.media_type !== mediaType || !payload.prompt) return;
  sessionStorage.removeItem(APPLY_KEY);
  promptInput.value = payload.prompt;
  promptInput.dispatchEvent(new Event('input', { bubbles: true }));
  toast(t('assistantPlan.applied'), 'success');
}
