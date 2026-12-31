import test from 'node:test';
import { rejectedReplyDisclosures } from '../app/www/assets/studio/components/assistant-message-content.js';
import assert from 'node:assert/strict';
import { setLanguage, t } from '../app/www/assets/studio/i18n.js';
import { mediaProgressKey, mediaProgress, isActionAsset } from '../app/www/assets/studio/lib/assistant-media-presentation.js';
import { runEventText, runSummary, runText } from '../app/www/assets/studio/lib/assistant-run-copy.js';
import { actionPolicyText, actionText, actionValue, actionVersion, artworkLinkLabel } from '../app/www/assets/studio/lib/assistant-action-copy.js';
import { displayJobStage, displayJobEventType, displayJobProvider, displayJobErrorHint, showJobErrorMessage } from '../app/www/assets/studio/lib/job-display.js';
import '../app/www/assets/studio/components/assistant-progress.js';
import { safeSearchSourceUrl } from '../app/www/assets/studio/components/assistant-search.js';
import { businessObservationKey, businessObservationText } from '../app/www/assets/studio/lib/assistant-business-observation.js';
import '../app/www/assets/studio/components/assistant-action-card.js';

const preferences = new Map();
globalThis.localStorage = { getItem: key => preferences.get(key), setItem: (key, value) => preferences.set(key, value) };
const job = { id: 'a'.repeat(32), kind: 'video', status: 'running', stage: 'video_poll', external_task_present: true };
const asset = { job_id: job.id, url_path: '/generated/video.mp4' };

test('assistant business observations use server receipts, not prose, and never claim old unknown evidence is zero', () => {
  for (const language of ['zh-CN', 'en-US']) {
    setLanguage(language);
    const scope = { version: 1, answer_is_receipt: false, scope: 'read_or_propose',
      cleanup: 'not_available', media_execution: 'human_confirmation_required' };
    const none = businessObservationText({ ...scope, proposal_revision_count: 0 });
    const one = businessObservationText({ ...scope, proposal_revision_count: 1, proposal_revisions: [{ action_id: 'a'.repeat(32), version: 3 }] });
    const legacy = businessObservationText({ version: 0, answer_is_receipt: false, proposal_revision_count: null });
    assert.match(none, /无提案修订|No proposal/);
    const rejected = { ...scope, proposal_revision_count: 0, proposal_write_outcome: 'rejected_without_commit' };
    assert.match(businessObservationText(rejected), /未能创建或修改草案|No draft was created or changed/);
    // The UI labels original prose as unverified only for this receipt key. Other errors,
    // mixed commits, ordinary turns and pre-upgrade/incomplete history retain it.
    assert.equal(businessObservationKey(rejected), 'assistantChat.businessRejected');
    for (const observation of [
      { ...rejected, proposal_write_outcome: undefined },
      { ...rejected, proposal_write_outcome: 'tool_error' },
      { ...rejected, proposal_revision_count: 1 },
      { ...rejected, proposal_revision_count: null },
      { ...rejected, receipts_complete: false },
      { ...rejected, version: 0 },
      { ...rejected, scope: 'search_only' },
      { ...rejected, answer_is_receipt: true },
      undefined,
    ]) assert.notEqual(businessObservationKey(observation), 'assistantChat.businessRejected');
    assert.match(t('assistantChat.originalReply'), /不代表执行结果|not an execution result/);
    assert.equal(businessObservationText({ ...rejected, receipts_complete: false }), none);
    assert.equal(businessObservationText({ ...rejected, proposal_revision_count: 1 }), one);
    assert.match(one, /1/); assert.doesNotMatch(one, /aaaa|version|生成成功|generated successfully/);
    assert.match(legacy, /未完整核验|not fully verified/);
    assert.equal(businessObservationText({ ...scope, proposal_revision_count: null }), legacy);
    assert.equal(businessObservationText({ ...scope, scope: 'search_only', proposal_revision_count: 0 }), '');
    assert.equal(businessObservationText({ ...scope, answer_is_receipt: true, proposal_revision_count: 0 }), '');
    assert.equal(businessObservationText({ ...scope, proposal_revision_count: -1 }), legacy);
    assert.equal(businessObservationText(undefined), '');
  }
});

test('a completed assistant reply never implies media generation finished', () => {
  setLanguage('zh-CN');
  const summary = runSummary({ run: { status: 'succeeded' } });
  assert.match(summary, /答复/); assert.doesNotMatch(summary, /作品|生成成功/);
  assert.equal(mediaProgressKey(job), 'video');
});
test('saved requires a completed job and its own controlled asset', () => {
  const done = { ...job, status: 'succeeded' };
  assert.equal(mediaProgressKey(done), 'completed');
  assert.equal(mediaProgressKey(done, [{ ...asset, job_id: 'other' }]), 'completed');
  assert.equal(mediaProgressKey(done, [{ ...asset, url_path: 'https://elsewhere.invalid/result' }]), 'completed');
  assert.equal(mediaProgressKey(done, [asset]), 'saved');
  assert.notEqual(mediaProgressKey(job, [asset]), 'saved');
});
test('asset links reject traversal, signed URLs, and other jobs', () => {
  for (const path of ['/generated/../x', '/generated/%2e%2e/x', '/generated/a.mp4?token=secret', '/generated/%2fx']) {
    assert.equal(isActionAsset({ ...asset, url_path: path }, job), false);
  }
  assert.equal(isActionAsset(asset, job), true);
});
test('polling and saving remain distinct observations without invented percentage', () => {
  assert.equal(mediaProgressKey(job), 'video');
  assert.equal(mediaProgressKey({ ...job, external_task_present: false }), 'checking');
  assert.equal(mediaProgressKey({ ...job, stage: 'asset_import' }), 'saving');
  assert.equal(mediaProgressKey({ ...job, error_code: 'video_poll_failed' }), 'poll_retry');
  assert.doesNotMatch(mediaProgress(job), /\d+%|分钟后|轮询/);
});
test('unknown submission and exhausted waiting never suggest automatic resubmission', () => {
  setLanguage('zh-CN');
  const uncertain = { ...job, status: 'failed', error_code: 'video_submit_ambiguous' };
  assert.equal(mediaProgressKey(uncertain), 'uncertain'); assert.match(mediaProgress(uncertain), /不能确认|不确定/);
  assert.doesNotMatch(mediaProgress(uncertain), /点击重试|自动重试|重新生成即可/);
  assert.equal(mediaProgressKey({ ...uncertain, error_code: 'video_poll_timeout' }), 'timeout');
});
test('confirmed video queue rejection uses the same localized copy in Jobs and Assistant', () => {
  const failure = { ...job, status: 'failed', error_code: 'video_submit_queue_full', error_message: 'HTTP 503' };
  for (const [locale, copy] of [['zh-CN', /队列已满.*本次未受理/], ['en-US', /queue is full.*request was not accepted/]]) {
    setLanguage(locale);
    const hint = displayJobErrorHint(failure);
    assert.match(hint, copy);
    assert.equal(mediaProgress(failure), hint);
    assert.equal(showJobErrorMessage(failure), false);
    const ambiguous = { ...failure, error_code: 'video_submit_ambiguous' };
    assert.doesNotMatch(displayJobErrorHint(ambiguous), copy);
    assert.equal(showJobErrorMessage(ambiguous), true);
  }
});
test('failed saves and authentication cannot be mislabeled as successful work or content refusal', () => {
  const failure = { ...job, status: 'failed' };
  assert.equal(mediaProgressKey({ ...failure, error_code: 'video_asset_import_failed' }, [asset]), 'save_failed');
  assert.equal(mediaProgressKey({ ...failure, error_category: 'auth_failed' }), 'auth');
  assert.equal(mediaProgressKey({ ...failure, error_category: 'content_filtered' }), 'filtered');
  assert.equal(mediaProgressKey({ ...failure, error_category: 'future_secret_code' }), 'failed');
  for (const category of ['__proto__', 'constructor', 'toString']) assert.equal(mediaProgressKey({ ...failure, error_category: category }), 'failed');
});
test('tool success does not claim a matching result and unknown names never reach prose', () => {
  const text = runEventText({ event_type: 'tool_finished', payload: { name: 'asset_search', status: 'success' } });
  assert.doesNotMatch(text, /已找到|生成成功/);
  assert.doesNotMatch(runEventText({ event_type: 'tool_started', payload: { name: '<secret-tool-body>' } }), /secret-tool/);
  assert.equal(runEventText({ event_type: 'future_raw_event' }), null);
  assert.doesNotMatch(runEventText({ event_type: 'tool_finished', payload: { name: 'propose_image', status: 'error' } }), /已整理|已生成/);
  assert.doesNotMatch(runEventText({ event_type: 'tool_finished', payload: { name: 'propose_image', status: 'future_status' } }), /已整理|已生成/);
});
test('unknown tools distinguish an active check from a completed, failed, or unconfirmed step in both languages', () => {
  for (const language of ['zh-CN', 'en-US']) {
    setLanguage(language);
    const payload = { name: '<private-future-tool>' };
    const started = runEventText({ event_type: 'tool_started', payload });
    const finished = runEventText({ event_type: 'tool_finished', payload: { ...payload, status: 'success' } });
    const failed = runEventText({ event_type: 'tool_finished', payload: { ...payload, status: 'error' } });
    const unconfirmed = runEventText({ event_type: 'tool_finished', payload: { ...payload, status: 'future-status' } });
    assert.equal(new Set([started, finished, failed, unconfirmed]).size, 4);
    for (const value of [started, finished, failed, unconfirmed]) {
      assert.equal(typeof value, 'string');
      assert.doesNotMatch(value, /private-future|assistant\.run\./);
    }
    assert.equal(runText('__proto__'), runText('unavailable'));
    assert.equal(runText('constructor'), runText('unavailable'));
    assert.equal(runEventText({ event_type: '__proto__' }), null);
  }
});
test('English uses the same safety distinctions and preserves exact creative values', () => {
  setLanguage('en-US');
  assert.match(mediaProgress({ ...job, status: 'succeeded' }, [asset]), /saved/);
  assert.match(mediaProgress({ ...job, status: 'failed', error_code: 'video_submit_ambiguous' }), /unclear/);
  const creative = 'auto submit video_poll <tag> 自然光';
  assert.equal(actionValue('prompt', creative), creative);
  assert.equal(actionValue('model', 'agnes-video-v2.5'), 'agnes-video-v2.5');
  assert.equal(actionValue('response_format', 'url'), 'Work link');
});
test('artwork links have short visible labels and distinguish works for screen readers', () => {
  for (const [language, view] of [['zh-CN', '查看作品'], ['en-US', 'View work']]) {
    setLanguage(language);
    assert.deepEqual(artworkLinkLabel(0, 1, null), { label: view, accessibleName: view });
    assert.deepEqual(artworkLinkLabel(1, 2, 'Rainy   forest'), {
      label: view + ' 2', accessibleName: view + ' 2 · Rainy forest',
    });
    assert.match(artworkLinkLabel(0, 1, 'A'.repeat(300)).accessibleName, /A{47}…$/);
    const error = actionText('invalid_builtin_image_use_model_only');
    assert.notEqual(error, actionText('generic_error'));
    assert.match(error, /已选模型|selected model/);
  }
});

test('confirmation copy translates the revision and falls back for unknown policy and error codes', () => {
  for (const [language, confirm, submitted, version, yes] of [
    ['zh-CN', '确认并提交', '已确认并提交', '第 3 版', '是'],
    ['en-US', 'Confirm and submit', 'Confirmed and submitted', 'Revision 3', 'Yes'],
  ]) {
    setLanguage(language);
    assert.equal(actionText('confirm'), confirm);
    assert.equal(actionText('submitted'), submitted);
    assert.equal(actionVersion(3), version);
    assert.equal(actionValue('watermark', true), yes);
    assert.equal(actionValue('output_format', 'png'), 'PNG');
    assert.equal(actionText('__proto__'), actionText('generic_error'));
    assert.equal(actionPolicyText('billing', 'future_code'), actionPolicyText('billing', 'unknown'));
    assert.equal(actionPolicyText('review', 'future_code'), actionPolicyText('review', 'unknown'));
    assert.notEqual(actionPolicyText('billing', 'unknown'), actionPolicyText('review', 'unknown'));
  }
});

test('shared job stage and event labels remove worker and polling jargon', () => {
  setLanguage('zh-CN');
  for (const stage of ['video_submit', 'video_poll', 'asset_import', 'provider_poll']) assert.doesNotMatch(displayJobStage(stage), /轮询|资产导入|video_/);
  assert.equal(displayJobProvider('agnes_video'), 'Agnes 视频');
  assert.equal(displayJobProvider('custom:real-channel-id'), 'custom:real-channel-id');
  for (const event of ['dispatch_published', 'worker_attempt_started', 'worker_attempt_succeeded']) assert.doesNotMatch(displayJobEventType(event), /Worker|worker_/);
});


test('only plain public HTTP(S) links can become search citations', () => {
  assert.equal(safeSearchSourceUrl('https://example.org/docs'), 'https://example.org/docs');
  for (const value of ['javascript:alert(1)', 'file:///etc/passwd', '/generated/a.png',
    'https://user:password@example.org', 'https://example.org/?token=secret', 'https://example.org/#fragment',
    'http://localhost:8080', 'http://192.168.1.2', 'http://[::1]', 'http://nas.local',
    'http://2130706433', 'https://a.example.org/with space', null]) {
    assert.equal(safeSearchSourceUrl(value), null, String(value));
  }
});

test('web search progress uses translated prose without claiming source pages were verified', () => {
  for (const language of ['zh-CN','en-US']) {
    setLanguage(language);
    const text = runEventText({ event_type: 'tool_finished', payload: { name: 'web_search', status: 'success' } });
    assert.doesNotMatch(text, /assistant\.run\.|核实|verified/i);
  }
});

test('rejected proposal shows labelled, inert model prose; disclosure choices stay scoped', tctx => {
  const node = () => ({ open: false, children: [], append(...xs) { this.children.push(...xs); },
    appendChild(x) { this.append(x); }, get firstElementChild() { return this.children[0]; },
    setAttribute() {}, focus() { document.activeElement = this; } });
  const prior = globalThis.document;
  globalThis.document = { createElement(tag) { return Object.assign(node(), { tag }); }, createTextNode: String };
  tctx.after(() => { if (prior === undefined) delete globalThis.document; else globalThis.document = prior; });
  const view = rejectedReplyDisclosures(), identity = ['user','one',false,'reply'];
  assert.equal(view.render(identity, '  '), null);
  const reply = view.render(identity, '**tip** /generated/unverified.png');
  assert.equal(reply.open, true);
  assert.match(reply.firstElementChild.children[0], /不代表执行结果|not an execution result/);
  const body = reply.children[1];
  assert.ok(body.children.includes('/generated/unverified.png'));
  assert.deepEqual(body.children.filter(item => item.tag).map(item => item.tag), ['strong']);
  reply.open = false; reply.firstElementChild.focus();
  const focus = view.beforeRender(false);
  const history = view.render(identity, 'later');
  assert.equal(history.open, false);
  view.restoreFocus(focus); assert.equal(document.activeElement, history.firstElementChild);
  assert.equal(view.render(['user','two',false,'reply'], 'other').open, true);
  view.beforeRender(true); assert.equal(view.render(identity, 'new scope').open, true);
});

test('terminal run prioritizes definite proposal rejection over finished answer without changing routine chat', () => {
  const scope = { version: 1, answer_is_receipt: false, scope: 'read_or_propose',
    cleanup: 'not_available', media_execution: 'human_confirmation_required' };
  const none = { ...scope, proposal_revision_count: 0 };
  const rejected = { ...none, proposal_write_outcome: 'rejected_without_commit' };
  const mixed = { ...scope, proposal_revision_count: 1, proposal_write_outcome: 'rejected_after_commit' };
  const state = (observation, status = 'succeeded') => ({run: {status, output: {business_observation: observation}}});
  for (const lang of ['zh-CN', 'en-US']) {
    setLanguage(lang);
    assert.equal(runSummary(state(rejected)), businessObservationText(rejected));
    assert.equal(runSummary(state(mixed)), businessObservationText(mixed));
    assert.equal(businessObservationKey(mixed), 'assistantChat.businessRejectedAfterCommit');
    for (const item of [{...mixed, proposal_revision_count: 0}, {...mixed, receipts_complete: false}, {...mixed, scope: 'search_only'}]) {
      assert.notEqual(businessObservationKey(item), 'assistantChat.businessRejectedAfterCommit');
    }
    assert.equal(runSummary(state(none)), runText('succeeded'));
    assert.equal(runSummary(state(rejected, 'running')), runText('running'));
    assert.equal(runSummary({...state(rejected), disconnected: true}), runText('reconnecting'));
    assert.equal(runSummary({...state(mixed), error: 'connection_error'}), runText('connection_error'));
    assert.match(businessObservationText(mixed), /最后一次未能保存|last change was not saved/);
    assert.match(t('assistantChat.businessNoProposalSummary'), /无新提案|No new or changed proposal/);
    assert.match(businessObservationText({...mixed, proposal_write_outcome: undefined}), /实际参数|actual parameters/);
    assert.match(actionText('costMayApply'), /可能收费|may incur a charge/);
    assert.match(actionText('draftNotSubmitted'), /尚未提交|has not been submitted/);
    assert.match(actionText('draftBlocked'), /暂不能提交|Cannot submit yet/);
    assert.match(actionText('negativeNotSet'), /未设置|not set/);
    assert.notEqual(actionText('invalid_image_operation_field'), actionText('generic_error'));
  }
});
