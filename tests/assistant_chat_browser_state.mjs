import test from 'node:test';
import assert from 'node:assert/strict';
import { createSseParser, eventSequence } from '../app/www/assets/studio/lib/assistant-sse.js';
import { observeRun } from '../app/www/assets/studio/lib/assistant-run-observer.js';
import { AssistantChatController } from '../app/www/assets/studio/lib/assistant-chat-controller.js';
import { assistantStorage } from '../app/www/assets/studio/lib/assistant-storage.js';
import { catalogModelChoices, modelSelectionSnapshot } from '../app/www/assets/studio/lib/assistant-model-selection.js';

const id = 'a'.repeat(32), sid = 'b'.repeat(32);
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { resolve, promise }; };
const memory = () => { const values = new Map(); return { getItem: (k) => values.get(k) || null, setItem: (k, v) => values.set(k, v), removeItem: (k) => values.delete(k) }; };
const run = (status = 'queued') => ({ id, session_id: sid, status, event_seq: 0, user_message_id: 'user-id', assistant_message_id: 'answer-id' });
const controller = (api, storage = memory()) => {
  const c = new AssistantChatController(api, storage, () => {});
  Object.assign(c.state, { owner: 'alice', loading: false, runtime: { can_submit: true } });
  c.store = assistantStorage(storage, 'alice'); c.follow = () => {}; c.refreshLists = async () => {};
  return c;
};

test('new conversation waits for initial history restoration before clearing the selection', async () => {
  const gate = deferred(), storage = memory();
  assistantStorage(storage, 'alice').write({ sessionId: sid });
  const c = new AssistantChatController({ get: async path => {
    if (path === '/admin/me') return { username: 'alice' };
    if (path.includes('/conversations?')) return { items: [{ id: sid }] };
    if (path.includes('/sessions?')) return { items: [] };
    if (path.endsWith('/runtime')) { await gate.promise; return { can_submit: true }; }
    if (path.endsWith('/activity')) return { run: null };
    return { session: { id: sid }, messages: [{ content: 'old history' }] };
  } }, storage, () => {});
  try {
    const init = c.init(); await new Promise(resolve => setImmediate(resolve));
    const epoch = c.epoch; c.fresh(); assert.equal(c.epoch, epoch);
    gate.resolve(); await init; c.fresh();
    assert.equal(c.state.session, null); assert.deepEqual(c.state.messages, []);
    assert.equal(assistantStorage(storage, 'alice').read().sessionId, null);
  } finally { c.close(); }
});

test('SSE handles UTF-8 text, chunked CRLF and multiline data without swallowing callback errors', () => {
  const frames = [], feed = createSseParser((frame) => frames.push(frame));
  for (const part of [': ping\r', '\nevent: tool_started\r\nid: abc:1\r\ndata: {"text":\r', '\ndata: "月光"}\r\n\r', '\n']) feed(part);
  assert.deepEqual(frames, [{ event: 'tool_started', id: 'abc:1', data: { text: '月光' } }]);
  const bad = createSseParser(() => { throw new Error('handler failure'); });
  assert.throws(() => bad('data: {}\n\n'), /handler failure/);
  assert.throws(() => createSseParser(() => {})('data: not-json\n\n'), SyntaxError);
  assert.throws(() => createSseParser(() => {})('data: ' + 'x'.repeat(1048577) + '\n'), /size/);
});

test('event cursors deduplicate replay and reject gaps or a different run', () => {
  const frame = { id: `${id}:2`, data: { run_id: id, sequence: 2 } };
  assert.equal(eventSequence(frame, id, 1), 2);
  assert.equal(eventSequence(frame, id, 2), null);
  assert.throws(() => eventSequence(frame, id, 0), /Missing/);
  assert.throws(() => eventSequence(frame, sid, 1), /Invalid/);
});

test('reconnect only reads saved events and resumes after the last delivered sequence', async () => {
  const paths = [], events = [], states = [];
  const api = { async stream(path, { onEvent }) {
    paths.push(path); const sequence = paths.length;
    onEvent({ id: `${id}:${sequence}`, event: 'started', data: { run_id: id, sequence } });
    if (paths.length === 1) throw new TypeError('socket closed');
    onEvent({ event: 'done', data: { run: { ...run('succeeded'), event_seq: 2 } } });
  }, post() { assert.fail('断线不能再次提交'); } };
  await observeRun(api, id, { signal: new AbortController().signal, onRun: (value) => states.push(value), onEvent: (event) => events.push(event), onConnection() {} });
  assert.deepEqual(paths.map((path) => path.split('after=')[1]), ['0', '1']);
  assert.deepEqual(events.map((event) => event.sequence), [1, 2]);
  assert.equal(states.at(-1).status, 'succeeded');
});

test('terminal 204 response recovers status with a GET and needs no new submission', async () => {
  let gets = 0, latest;
  await observeRun({ stream: async () => {}, get: async () => { gets += 1; return { run: run('failed') }; } }, id,
    { signal: new AbortController().signal, onRun: (value) => { latest = value; }, onEvent() {}, onConnection() {} });
  assert.equal(gets, 1); assert.equal(latest.status, 'failed');
});

test('double Enter and an uncertain admission retry keep one intent and the same keys', async () => {
  const gate = deferred(), posts = [], admitted = new Set(); let first = true;
  const api = { get: async () => ({ username: 'alice' }), async post(path, payload) {
    posts.push({ path, payload });
    if (path.endsWith('/conversations')) { await gate.promise; return { session: { id: payload.request_key, title: payload.title } }; }
    admitted.add(payload.request_key);
    if (first) { first = false; throw new TypeError('response lost'); }
    return { run: run() };
  } };
  const c = controller(api), sending = c.submit('最近失败的任务');
  assert.equal(await c.submit('重复回车'), false);
  gate.resolve(); await sending;
  assert.ok(c.state.pending); const key = c.state.pending.key;
  await c.retry();
  const submissions = posts.filter((p) => p.path.endsWith('/runs'));
  assert.equal(submissions.length, 2);
  assert.equal(submissions[0].payload.request_key, key);
  assert.deepEqual(submissions[0], submissions[1]);
  assert.equal(admitted.size, 1); assert.equal(c.state.pending, null);
});

test('exact choices use catalog IDs and digest, keep unavailable models distinct from retired ones', () => {
  const digest = 'a'.repeat(64);
  const model = { id: 'provider:k', provider_id: 'provider', provider_model: 'Vendor/K',
    display_name: 'Kolors', policy: { billing: 'usage_credits' }, media_type: 'image', selectable: true, status: 'release', aliases: ['guess'] };
  const choices = catalogModelChoices({
    catalog_digest: digest,
    providers: [{ id: 'provider', display_name: 'Fixture Provider', ui_group: 'builtin_image', runtime: { enabled: false } }],
    models: [model, { ...model, id: 'reserved', status: 'reserved' },
      { ...model, id: 'retired', policy: { lifecycle: 'retired' } },
      { ...model, id: 'disabled', selectable: false }, { ...model, id: 'duplicate' },
      { ...model, id: 'duplicate' }, null],
  });
  assert.deepEqual(choices, [{ selection: { catalog_id: model.id, catalog_digest: digest },
    label: 'Kolors · Fixture Provider · Vendor/K', availability: 'availability.disabled', billing: 'usage_credits' }]);
  assert.equal(modelSelectionSnapshot({ catalog_id: model.id, catalog_digest: digest.toUpperCase() }), null);
  assert.equal(modelSelectionSnapshot({ catalog_id: model.id, catalog_digest: digest, alias: 'guess' }), null);
});

test('selected model is one-turn, mutually exclusive with search, and retries the full saved intent unchanged', async () => {
  const storage = memory(), posts = [], selection = { catalog_id: 'provider:k', catalog_digest: 'b'.repeat(64) };
  let lost = true;
  const api = { get: async () => ({ username: 'alice' }), post: async (path, payload) => {
    if (path.endsWith('/conversations')) return { session: { id: payload.request_key } };
    posts.push(structuredClone(payload));
    if (lost) { lost = false; throw new TypeError('lost'); }
    return { run: run() };
  } };
  const c = controller(api, storage); c.state.webSearchAvailable = true;
  assert.equal(await c.submit('conflict', { modelSelection: selection, webSearchQuery: 'public query' }), false);
  assert.equal(await c.submit('forged', { modelSelection: { ...selection, extra: true } }), false);
  await c.submit('proposal only', { modelSelection: selection, modelSelectionLabel: 'Reviewed Model' });
  selection.catalog_id = 'changed'; // A later mutable caller object isn't the saved approval.
  const stored = c.store.read().pending;
  assert.equal(stored.modelSelection.catalog_id, 'provider:k');
  assert.equal(stored.modelSelectionLabel, 'Reviewed Model');
  c.close();
  const resumed = controller(api, storage);
  resumed.state.session = { id: stored.sessionId };
  resumed.state.pending = stored;
  await resumed.retry();
  assert.deepEqual(posts[0], posts[1]);
  assert.equal(resumed.store.read().pending, null);
  resumed.state.run = null;
  await resumed.submit('ordinary chat');
  assert.equal('model_selection' in posts[2], false);
});

test('definitive stale-catalog rejection keeps only user text and requires new selection', async () => {
  const storage = memory(), posts = [];
  const c = controller({ get: async () => ({ username: 'alice' }), post: async (path, payload) => {
    if (path.endsWith('/conversations')) return { session: { id: payload.request_key } };
    posts.push(payload);
    if (posts.length === 1) throw Object.assign(new Error('stale'), { status: 409, safe: { code: 'model_selection_catalog_changed' } });
    return { run: run() };
  } }, storage);
  await c.submit('retry my draft', { modelSelection: { catalog_id: 'provider:k', catalog_digest: 'a'.repeat(64) } });
  assert.equal(c.state.error, 'model_selection_catalog_changed');
  assert.equal(c.state.rejectedDraft, 'retry my draft');
  assert.equal(c.store.read().pending, null);
  assert.equal(c.store.draft(c.state.session.id), 'retry my draft');
  assert.equal(assistantStorage(storage, 'bob').read().pending, undefined);
  await c.submit('retry my draft');
  assert.equal('model_selection' in posts[1], false);
  assert.notEqual(posts[0].request_key, posts[1].request_key);
});

test('closing during an acknowledged POST clears pending text and never attaches a hidden subscriber', async () => {
  const gate = deferred(), storage = memory(); let followed = 0;
  const c = controller({ get: async () => ({ username: 'alice' }), post: async (path, payload) => path.endsWith('/conversations')
    ? { session: { id: payload.request_key } } : gate.promise }, storage);
  c.follow = () => { followed += 1; };
  const sending = c.submit('私有描述'); await new Promise((r) => setImmediate(r)); c.close();
  gate.resolve({ run: run() }); await sending;
  assert.equal(followed, 0); assert.equal(assistantStorage(storage, 'alice').read().pending, null);
});

test('account changes prevent a pending text from being submitted and clear its browser record', async () => {
  let posts = 0;
  const storage = memory(), c = controller({ get: async () => ({ username: 'bob' }), post: async () => { posts += 1; } }, storage);
  await c.submit('Alice 的私有输入');
  assert.equal(posts, 0); assert.equal(c.state.error, 'authentication_expired');
  assert.deepEqual(assistantStorage(storage, 'alice').read(), {});
});

test('a new account cannot restore another account pending text', () => {
  const storage = memory();
  assistantStorage(storage, 'alice').write({ sessionId: sid, pending: { key: id, sessionId: sid, message: '只给 Alice' } });
  assert.deepEqual(assistantStorage(storage, 'bob').read(), {});
});

test('late history from the previous conversation cannot overwrite the selected conversation', async () => {
  const old = deferred();
  const c = controller({ get: async (path) => path.endsWith('/activity') ? { run: null } : path.endsWith('/old') ? old.promise
    : { session: { id: sid }, messages: [{ id: 'new', content: '当前对话' }] } });
  const opening = c.open('old'); await c.open(sid);
  old.resolve({ session: { id: 'old' }, messages: [{ id: 'old', content: '迟到回复' }] }); await opening;
  assert.equal(c.state.session.id, sid); assert.equal(c.state.messages[0].content, '当前对话');
});

test('stopping uses explicit cancellation while closing only detaches the subscription', async () => {
  const posts = [], c = controller({ post: async (path) => { posts.push(path); return { run: run('canceled') }; } });
  c.state.run = run(); await c.cancel(); assert.equal(c.state.run.status, 'canceled');
  c.close(); assert.deepEqual(posts, [`/admin/assistant/runs/${id}/cancel`]);
});


test('ordinary chats do not send a search query and unavailable search cannot be submitted', async () => {
  const posts = [];
  const c = controller({ get: async () => ({ username: 'alice' }), post: async (path, payload) => {
    posts.push({ path, payload });
    return path.endsWith('/conversations') ? { session: { id: payload.request_key } } : { run: run() };
  } });
  assert.equal(await c.submit('ordinary chat', { webSearchQuery: 'public search' }), false);
  assert.equal(posts.length, 0);
  assert.equal(await c.submit('ordinary chat'), true);
  assert.equal(Object.hasOwn(posts.at(-1).payload, 'web_search_query'), false);
});

test('a separately approved search query is retained with the same request key after lost response and restored state', async () => {
  const posts = [], storage = memory(); let lost = true;
  const api = { get: async () => ({ username: 'alice' }), post: async (path, payload) => {
    posts.push({ path, payload });
    if (path.endsWith('/conversations')) return { session: { id: payload.request_key } };
    if (lost) { lost = false; throw new TypeError('response lost'); }
    return { run: run() };
  } };
  const c = controller(api, storage); c.state.webSearchAvailable = true;
  assert.equal(await c.submit('private context', { webSearchQuery: ' ' }), false);
  assert.equal(await c.submit('private context', { webSearchQuery: 'x'.repeat(301) }), false);
  assert.equal(await c.submit('private context', { webSearchQuery: '  public model docs  ' }), true);
  const original = posts.filter(p => p.path.endsWith('/runs'))[0].payload;
  assert.equal(original.message, 'private context');
  assert.equal(original.web_search_query, 'public model docs');
  assert.equal(assistantStorage(storage, 'alice').read().pending.webSearchQuery, 'public model docs');
  const restored = controller(api, storage);
  restored.state.pending = assistantStorage(storage, 'alice').read().pending;
  restored.state.webSearchAvailable = false;
  await restored.retry();
  assert.deepEqual(posts.filter(p => p.path.endsWith('/runs')).at(-1).payload, original);
  assert.equal(assistantStorage(storage, 'alice').read().pending, null);
});

test('missing optional search-status endpoint does not prevent normal assistant startup', async () => {
  const calls = [];
  const c = controller({ get: async path => {
    calls.push(path);
    if (path.endsWith('/web-search/status')) { const err = Error('not found'); err.status = 404; throw err; }
    if (path.endsWith('/runtime')) return { can_submit: true };
    throw Error(path);
  } });
  await c.refreshRuntime();
  assert.equal(c.state.runtime.can_submit, true);
  assert.equal(c.state.webSearchAvailable, false);
  assert.equal(c.state.error, null);
  assert.ok(calls.some(path => path.endsWith('/web-search/status')));
});

test('malformed saved search authorization is never silently reinterpreted on replay', () => {
  const storage = memory(), st = assistantStorage(storage, 'alice');
  st.write({ sessionId: sid, pending: { key: id, sessionId: sid, message: 'private input', webSearchQuery: { query: 'untrusted' } } });
  assert.deepEqual(st.read(), { sessionId: sid });
});

test('unvalidated search text is never a new conversation title, including a recovered old intent', async () => {
  const storage=memory(),posts=[];
  const api={get:async()=>({username:'alice'}),post:async(path,payload)=>{
    posts.push({path,payload});
    if(path.endsWith('/conversations'))return {session:{id:payload.request_key,title:payload.title}};
    throw Object.assign(Error('blocked'),{status:422,safe:{code:'invalid_public_search_query'}});
  }};
  const secret='synthetic rejected search text';
  const current=controller(api,storage);current.state.webSearchAvailable=true;
  await current.submit(secret,{webSearchQuery:secret});
  assert.equal(posts[0].payload.title,'New chat');
  assert.equal(current.store.draft(current.state.session.id),secret);
  assert.equal(current.store.read().pending,null);
  current.close();
  // A pre-upgrade pending intent may still contain its old suggested title.
  // Retrying that intent must not write the sensitive title to the server.
  const old={key:id,sessionId:sid,create:true,message:secret,webSearchQuery:secret,title:secret,language:'zh'};
  const next=controller(api,storage);
  next.store.write({sessionId:sid,pending:old});
  next.state.pending=old;
  await next.retry();
  assert.equal(posts[2].payload.title,'新建对话');
  assert.equal(posts[3].payload.web_search_query,secret);
  assert.equal(next.store.read().pending,null);
  assert.equal(next.store.draft(sid),secret);
  next.close();
});

test('rejected search restores an editable draft without an optimistic message or a retry grant', async () => {
  const posts = [], storage = memory();
  const c = controller({ get: async () => ({username:'alice'}), post: async (path, payload) => {
    posts.push(payload);
    if (path.endsWith('/conversations')) return {session:{id:payload.request_key}};
    if (payload.web_search_query) throw Object.assign(Error('rejected'), {status:422, safe:{code:'invalid_public_search_query'}});
    return {run:run()};
  }}, storage);
  c.state.webSearchAvailable = true;
  const privateDraft = '排查登录，密码：ExampleOnly123';
  assert.equal(await c.submit(privateDraft, {webSearchQuery:privateDraft}), false);
  assert.deepEqual(c.state.messages, []);
  assert.equal(c.state.rejectedDraft, privateDraft);
  assert.equal(c.state.error, 'invalid_public_search_query');
  assert.equal(c.state.pending, null);
  assert.equal(assistantStorage(storage, 'alice').read().pending, null);
  await c.retry();
  assert.equal(posts.length, 2);
  assert.equal(await c.submit('怎样重置密码'), true);
  assert.equal(Object.hasOwn(posts.at(-1), 'web_search_query'), false);
});

function admissionHarness(storage, username = 'alice', hold) {
  const other = 'c'.repeat(32), texts = [], sessions = [sid, other];
  const api = {
    get: async path => {
      if (path === '/admin/me') return { username };
      if (path.includes('/conversations?')) return { items: sessions.map(id => ({ id })) };
      if (path.includes('/sessions?')) return { items: [] };
      if (path.endsWith('/runtime')) return { can_submit:true };
      if (path.endsWith('/web-search/status')) return { enabled:true };
      if (path.endsWith('/activity')) return { run:null };
      assert.ok(sessions.includes(path.split('/').at(-1)), path);
      return { session:{id:path.split('/').at(-1)}, messages:[] };
    },
    post: async (path, payload) => {
      assert.ok(path.endsWith('/runs'));
      texts.push(payload);
      if (hold) await hold.promise;
      throw Object.assign(new Error('rejected'), {status:422, safe:{code:'invalid_public_search_query'}});
    }
  };
  return { other, texts, api, make: () => new AssistantChatController(api, storage, () => {}) };
}

test('ordinary unsent draft restores only its conversation and clears on successful submit', async () => {
  const storage=memory(), h=admissionHarness(storage,'alice');
  const first=h.make();await first.init();await first.open(sid);
  first.editDraft('plain unsent text');
  assert.equal(first.store.draft(sid),'plain unsent text');
  assert.equal(h.texts.length,0);
  first.close();first.editDraft('late closed edit');
  const reopened=h.make();await reopened.init();
  assert.equal(reopened.state.rejectedDraft,'plain unsent text');
  await reopened.open(h.other);assert.equal(reopened.state.rejectedDraft,'');
  reopened.editDraft('different conversation');await reopened.open(sid);
  assert.equal(reopened.state.rejectedDraft,'plain unsent text');
  const bob=admissionHarness(storage,'bob').make();await bob.init();await bob.open(sid);
  assert.equal(bob.state.rejectedDraft,'');bob.close();
  h.api.post=async (path, payload) => {
    assert.ok(path.endsWith('/runs'));
    h.texts.push(payload);
    return {run:run('succeeded')};
  };
  reopened.follow=()=>{};
  await reopened.submit('plain unsent text');
  assert.equal(h.texts.length,1);assert.equal(reopened.store.draft(sid),'');
  assert.equal(reopened.store.draft(h.other),'different conversation');
  assert.equal(reopened.store.read().pending,null);
  assert.equal('web_search_query' in h.texts[0],false);
  assert.equal('model_selection' in h.texts[0],false);
  reopened.close();
});

test('a closed panel settles its late rejection into an owner/conversation draft, never a retry', async () => {
  const storage=memory(), response=deferred(), h=admissionHarness(storage,'alice',response);
  const first=h.make(); await first.init(); await first.open(sid);
  const sent=first.submit('private draft',{webSearchQuery:'public query'});
  await new Promise(resolve=>setImmediate(resolve));first.close();

  // Reopen before the response too: the new instance must shed the stale retry affordance.
  const reopened=h.make();await reopened.init();assert.equal(reopened.state.pending.message,'private draft');
  response.resolve();await sent;
  assert.equal(reopened.state.rejectedDraft,'private draft');assert.equal(reopened.state.pending,null);
  assert.equal(reopened.state.messages.length,0);await reopened.retry();
  const record=assistantStorage(storage,'alice').read();
  assert.equal(record.drafts[sid],'private draft');assert.ok(!JSON.stringify(record).includes('public query'));
  reopened.editDraft('edited privately');await reopened.open(h.other);
  assert.equal(reopened.state.rejectedDraft,'');assert.equal(reopened.state.session.id,h.other);
  reopened.close();const next=h.make();await next.init();assert.equal(next.state.rejectedDraft,'');
  await next.open(sid);assert.equal(next.state.rejectedDraft,'edited privately');
  const bob=admissionHarness(storage,'bob').make();await bob.init();await bob.open(sid);assert.equal(bob.state.rejectedDraft,'');
  assert.equal(h.texts.length,1);bob.close();next.close();
});

test('a late rejection cannot write after logout or replace a newer request/draft', async () => {
  const {clearSession, captureSessionScope}=await import('../app/www/assets/studio/auth.js');
  const storage=memory(), oldStorage=globalThis.sessionStorage;
  globalThis.sessionStorage=storage;
  try {
    const response=deferred(), h=admissionHarness(storage,'alice',response);
    const first=new AssistantChatController(h.api,storage,()=>{},'en',captureSessionScope());
    await first.init();await first.open(sid);
    const sent=first.submit('old input',{webSearchQuery:'old consent'});await new Promise(r=>setImmediate(r));
    first.close();clearSession();assert.deepEqual(assistantStorage(storage,'alice').read(),{});
    const current=assistantStorage(storage,'alice');
    current.write({sessionId:h.other,pending:{key:id,sessionId:h.other,message:'separate intent'}});
    current.editDraft(sid,'a new draft');
    const previous=JSON.stringify(current.read());response.resolve();await sent;
    assert.equal(JSON.stringify(current.read()),previous);
    // Even without a login change, another request key cannot settle this intent.
    assert.equal(current.settle({key:sid,sessionId:h.other},h.other,{draft:'stale'},first),false);
    assert.equal(JSON.stringify(current.read()),previous);assert.equal(h.texts.length,1);
  } finally {
    if(oldStorage===undefined)delete globalThis.sessionStorage;else globalThis.sessionStorage=oldStorage;
  }
});

test('a reopened retry blocked on owner verification cannot submit a known rejected intent', async () => {
  const storage=memory(), response=deferred(), owner=deferred(), h=admissionHarness(storage,'alice',response);
  const old=h.make();await old.init();await old.open(sid);const first=old.submit('same intent');
  await new Promise(r=>setImmediate(r));old.close();
  const second=h.make();await second.init();
  second.verifyOwner=()=>owner.promise;const retry=second.retry();
  response.resolve();await first;owner.resolve();await retry;
  assert.equal(h.texts.length,1);assert.equal(second.state.rejectedDraft,'same intent');
  assert.equal(second.state.pending,null);second.close();
});

test('no matching local guide is different from unknown, failed or stale results', async () => {
  const old = deferred(), c = controller({ get: async path => {
    if (path.includes('first')) return await old.promise;
    if (path.includes('missing')) return { items: [] };
    throw new Error('offline');
  } });
  assert.equal(c.state.knowledge, null);
  const first = c.knowledge('first'); await c.knowledge('missing');
  old.resolve({ items: [{ title: 'older result' }] }); await first;
  assert.deepEqual(c.state.knowledge, []); assert.equal(c.state.error, null);
  await c.knowledge('broken'); assert.equal(c.state.knowledge, null); assert.equal(c.state.error, 'connection_error');
  await c.knowledge(''); assert.equal(c.state.error, 'knowledgeQueryLength'); c.close();
});
