const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync('static/js/session_storage.js', 'utf8');

function setup(responses) {
    const calls = [], modals = [];
    class Element {
        constructor(tag) { this.tag = tag; this.children = []; this.value = ''; this.style = { removeProperty() {} }; }
        append(...nodes) { this.children.push(...nodes); }
        setAttribute(key, value) { this[key] = value; }
    }
    const context = {
        URL, AbortController, setTimeout, clearTimeout,
        document: { createElement: tag => new Element(tag) },
        localStorage: { setItem() { throw Error('Cloud helper must not persist secrets or links'); } },
        Vani: { toast() {}, openModal(title, body, actions) { modals.push({ title, body, actions }); } },
        fetch: async (path, options) => {
            calls.push({ path, options });
            const next = responses.shift();
            if (next instanceof Error) throw next;
            return { ok: next.ok !== false, json: async () => next.body };
        }
    };
    context.window = context;
    vm.runInNewContext(source, context);
    return { context, calls, modals };
}
const result = {
    session_id: '3f466cf8-9811-4213-aa3d-253b2f55d473', expires_in: 300,
    downloads: { transcript: 'https://example.test/transcript?sig=fake', summary: 'https://example.test/summary?sig=fake' }
};
const session = { id: 'local-session', text: 'Meeting notes.', summary: 'Summary', summarySource: 'gemini' };

test('disabled or unreachable capability leaves cloud button hidden', async () => {
    for (const reply of [{ body: { enabled: false } }, new Error('offline')]) {
        const { context } = setup([reply]);
        const button = { hidden: true, style: { removeProperty() { throw Error('Must remain hidden'); } } };
        await context.VaniCloud.init(button);
        assert.equal(button.hidden, true);
    }
});
test('save sends access code only in header and persists only cloud reference through callback', async () => {
    const { context, calls, modals } = setup([{ body: result }]);
    let saved;
    context.VaniCloud.save(session, value => { saved = value; });
    const modal = modals.at(-1);
    const input = modal.body.children[1].children[0];
    input.value = 'test-only-access-code';
    await modal.actions[1].onClick();
    assert.equal(calls[0].path, '/sessions');
    assert.equal(calls[0].options.headers.Authorization, 'Bearer test-only-access-code');
    assert.equal(JSON.parse(calls[0].options.body).full_text, session.text);
    assert.equal(calls[0].options.body.includes('test-only-access-code'), false);
    assert.equal(input.value, '');
    assert.equal(saved.sessionId, result.session_id);
    assert.deepEqual(Object.keys(saved).sort(), ['savedAt', 'sessionId']);
    assert.equal(modals.at(-1).title, 'Cloud downloads');
    const anchor = modals.at(-1).body.children[1].children[0];
    assert.equal(anchor.referrerPolicy, 'no-referrer');
    assert.equal(anchor.href, result.downloads.transcript);
});
test('failed cloud save returns a clear message without replacing local/cloud reference', async () => {
    const { context, modals } = setup([{ ok: false, body: { detail: 'A valid cloud access code is required.' } }]);
    let saved = false;
    context.VaniCloud.save(session, () => { saved = true; });
    const modal = modals.at(-1);
    modal.body.children[1].children[0].value = 'wrong-code';
    await modal.actions[1].onClick();
    assert.equal(saved, false);
    assert.equal(modal.body.children[2].textContent, 'A valid cloud access code is required.');
});
test('refresh creates new download links without creating another snapshot', async () => {
    const { context, calls, modals } = setup([{ body: result }]);
    context.VaniCloud.download(result.session_id);
    const modal = modals.at(-1);
    modal.body.children[1].children[0].value = 'test-only-access-code';
    await modal.actions[1].onClick();
    assert.equal(calls[0].path, '/sessions/' + result.session_id + '/downloads');
    assert.equal(calls[0].options.method, undefined);
    assert.equal(calls[0].options.body, undefined);
});
