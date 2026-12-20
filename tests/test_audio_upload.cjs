const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync('static/js/audio_upload.js', 'utf8');
const ID = '3f466cf8-9811-4213-aa3d-253b2f55d473';
const configured = { enabled: true, max_bytes: 25 * 1024 * 1024, languages: { auto: 'Auto', 'mr-IN': 'Marathi' },
                     poll_interval_s: 5, job_timeout_s: 1800, region: 'ap-south-1' };
const prepared = { job_id: ID, upload_ticket: 'signed-test-ticket',
    upload: { url: 'https://vani-test.s3.ap-south-1.amazonaws.com/', fields: { key: 'uploads/test/source.mp3', policy: 'test-policy' } } };
const completed = { job_id: ID, status: 'COMPLETED', result: {
    text: 'Speaker 1 [00:01 - 00:03]: नमस्कार <img src=x>', srt: '1\n00:00:01,000 --> 00:00:03,000\nSpeaker 1: नमस्कार\n',
    language: 'mr-IN', segments: [{ speaker: 1, start: 1, end: 3, text: 'नमस्कार' }]
} };

function setup(replies) {
    const calls = [], handlers = new Map(), blobs = [], windowEvents = {};
    class Element {
        constructor(id) { this.id = id; this.value = ''; this.textContent = ''; this.hidden = false;
                          this.disabled = false; this.checked = true; this.files = []; this.children = []; }
        addEventListener(name, callback) { handlers.set(this.id + ':' + name, callback); }
        append(node) { this.children.push(node); }
        replaceChildren() { this.children = []; }
        set innerHTML(_) { throw Error('Use textContent, never provider HTML'); }
    }
    const ids = ['upload-form', 'status', 'access-code', 'submit-upload', 'check-status', 'stop-waiting',
                 'audio-file', 'language', 'speakers', 'consent', 'downloads', 'transcript', 'download-txt',
                 'download-srt', 'download-json', 'job-id', 'availability', 'file-help'];
    const elements = Object.fromEntries(ids.map(id => [id, new Element(id)]));
    elements['submit-upload'].disabled = true;
    elements['downloads'].hidden = true;
    elements['language'].value = 'auto';
    elements['speakers'].value = '2';
    elements['audio-file'].files = [{ name: 'meeting.mp3', size: 2048, bytes: 'FILE-BYTES-NEVER-IN-API' }];
    class TestURL extends URL {
        static createObjectURL(blob) { blobs.push(blob); return 'blob:test-' + blobs.length; }
        static revokeObjectURL() {}
    }
    class Form {
        constructor() { this.entries = []; }
        append(...entry) { this.entries.push(entry); }
    }
    const context = { document: { getElementById: id => elements[id], createElement: () => new Element('option') },
        URL: TestURL, Blob, FormData: Form, AbortController, setTimeout, clearTimeout,
        localStorage: { setItem() { throw Error('No persistence allowed'); } },
        sessionStorage: { setItem() { throw Error('No persistence allowed'); } },
        fetch: async (url, options) => {
            calls.push({ url, options });
            const next = replies.shift();
            if (typeof next === 'function') return next(url, options);
            if (next instanceof Error) throw next;
            return { ok: next?.ok !== false, status: next?.status || 200,
                     headers: { get: () => null }, json: async () => next?.body };
        }
    };
    context.window = { addEventListener(name, callback) { windowEvents[name] = callback; } };
    vm.runInNewContext(source, context);
    return { elements, calls, handlers, blobs, windowEvents };
}
async function settle(check) {
    for (let i = 0; i < 200; i++) {
        await new Promise(resolve => setImmediate(resolve));
        if (check()) return;
    }
    assert.fail('UI did not settle');
}
async function ready(state) { await settle(() => !state.elements['submit-upload'].disabled); }
async function submit(state, code = 'test-only-access-code') {
    state.elements['access-code'].value = code;
    state.handlers.get('upload-form:submit')({ preventDefault() {} });
    await settle(() => !state.elements['submit-upload'].disabled);
}

test('disabled feature leaves upload unavailable without sending private requests', async () => {
    const h = setup([{ body: { enabled: false } }]);
    await settle(() => h.elements['availability'].textContent.includes('disabled'));
    assert.equal(h.elements['submit-upload'].disabled, true);
    assert.equal(h.calls.length, 1);
});
test('audio is posted only to S3, credentials only to API, and TXT/SRT/JSON are local downloads', async () => {
    const h = setup([{ body: configured }, { body: prepared }, { ok: true }, { body: completed }]);
    await ready(h); await submit(h);
    assert.deepEqual(h.calls.map(call => call.url), ['/transcribe/config', '/transcribe/upload',
        prepared.upload.url, '/transcribe/start']);
    for (const index of [1, 3]) {
        assert.equal(h.calls[index].options.headers.Authorization, 'Bearer test-only-access-code');
        assert.equal(h.calls[index].options.body.includes('test-only-access-code'), false);
        assert.equal(h.calls[index].options.body.includes('FILE-BYTES-NEVER-IN-API'), false);
    }
    const s3 = h.calls[2].options;
    assert.equal(s3.headers, undefined);
    assert.equal(s3.credentials, 'omit');
    assert.equal(s3.body.entries.at(-1)[0], 'file');
    assert.equal(s3.body.entries.at(-1)[1], h.elements['audio-file'].files[0]);
    assert.equal(h.elements['access-code'].value, '');
    assert.equal(h.elements['transcript'].textContent, completed.result.text);
    assert.equal(h.elements['downloads'].hidden, false);
    assert.equal(h.blobs.length, 3);
    assert.equal(await h.blobs[0].text(), completed.result.text);
    assert.equal(await h.blobs[1].text(), completed.result.srt);
    assert.equal(JSON.parse(await h.blobs[2].text()).segments[0].speaker, 1);
});
test('oversized or unsupported file is rejected before requesting a signed upload', async () => {
    for (const file of [{ name: 'large.mp3', size: configured.max_bytes + 1 }, { name: 'x.exe', size: 20 }]) {
        const h = setup([{ body: configured }]);
        await ready(h); h.elements['audio-file'].files = [file]; await submit(h);
        assert.equal(h.calls.length, 1);
        assert.match(h.elements['status'].textContent, /supported audio file/);
    }
});
test('an unauthorized request clears the code and never uploads to S3', async () => {
    const h = setup([{ body: configured }, { ok: false, status: 401, body: { detail: 'A valid cloud access code is required.' } }]);
    await ready(h); await submit(h, 'wrong');
    assert.equal(h.calls.length, 2);
    assert.equal(h.elements['access-code'].value, '');
    assert.match(h.elements['status'].textContent, /valid cloud access code/);
});
test('unexpected upload host is rejected before file bytes leave the browser', async () => {
    const bad = { ...prepared, upload: { ...prepared.upload, url: 'https://example.test/steal' } };
    const h = setup([{ body: configured }, { body: bad }]);
    await ready(h); await submit(h);
    assert.equal(h.calls.length, 2);
    assert.match(h.elements['status'].textContent, /invalid S3/);
});
test('stopping during upload never requests a transcription start', async () => {
    const h = setup([{ body: configured }, { body: prepared },
        (_url, options) => new Promise((_resolve, reject) => {
            options.signal.addEventListener('abort', () => reject(Object.assign(Error('abort'), { name: 'AbortError' })));
        })]);
    await ready(h);
    h.elements['access-code'].value = 'test-only-access-code';
    h.handlers.get('upload-form:submit')({ preventDefault() {} });
    await settle(() => h.calls.length === 3);
    h.handlers.get('stop-waiting:click')();
    await settle(() => !h.elements['submit-upload'].disabled);
    assert.equal(h.calls.length, 3);
    assert.match(h.elements['status'].textContent, /Upload stopped/);
});
test('checking the last job uses GET without starting a second transcription', async () => {
    const h = setup([{ body: configured }, { body: prepared }, { ok: true },
        { ok: false, status: 401, body: { detail: 'Code rejected' } }, { body: completed }]);
    await ready(h); await submit(h);
    h.elements['access-code'].value = 'test-only-access-code';
    h.handlers.get('check-status:click')();
    await settle(() => !h.elements['submit-upload'].disabled);
    assert.equal(h.calls.at(-1).url, '/transcribe/' + ID);
    assert.equal(h.calls.at(-1).options.method, 'GET');
    assert.equal(h.calls.filter(call => call.url === '/transcribe/start').length, 1);
    assert.equal(h.elements['access-code'].value, '');
});
