// Direct-to-S3 audio uploads. No audio bytes or stored credentials go to FastAPI.
(function () {
    const el = id => document.getElementById(id);
    let config = null, busy = false, jobId = '', stop = false, controller = null;
    let objectUrls = [];
    const form = el('upload-form'), status = el('status'), codeInput = el('access-code');
    function setBusy(value) {
        busy = value;
        el('submit-upload').disabled = value || !config;
        el('check-status').disabled = value || !jobId || !config;
        el('stop-waiting').hidden = !value;
        for (const id of ['audio-file', 'language', 'speakers', 'consent']) el(id).disabled = value;
    }
    function clearDownloads() {
        for (const url of objectUrls) URL.revokeObjectURL(url);
        objectUrls = [];
        el('downloads').hidden = true;
        el('transcript').textContent = '';
    }
    async function fetchTimed(url, options, timeout) {
        controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeout);
        try { return await fetch(url, { ...options, signal: controller.signal }); }
        finally { clearTimeout(timer); controller = null; }
    }
    async function api(path, code, body) {
        let response;
        try {
            response = await fetchTimed(path, {
                method: body ? 'POST' : 'GET', cache: 'no-store',
                headers: { Authorization: 'Bearer ' + code, ...(body ? { 'Content-Type': 'application/json' } : {}) },
                ...(body ? { body: JSON.stringify(body) } : {})
            }, 35000);
        } catch (error) {
            if (error.name === 'AbortError') throw new Error(stop
                ? 'Stopped waiting. A submitted AWS job continues; check its job ID before starting another.'
                : 'The request timed out. A job may have started; use Check last job before another upload.');
            throw new Error('Network request failed. Check the last job before starting another upload.');
        }
        const result = await response.json();
        if (!response.ok) {
            const error = new Error(typeof result.detail === 'string' ? result.detail : 'Check the file and form values.');
            error.status = response.status;
            error.retryAfter = Number(response.headers.get('Retry-After')) || 0;
            throw error;
        }
        return result;
    }
    async function sendFile(upload, file) {
        const url = new URL(upload.url);
        if (url.protocol !== 'https:' || !/\.s3\.[a-z0-9-]+\.amazonaws\.com$/.test(url.hostname)) {
            throw new Error('The server returned an invalid S3 upload location.');
        }
        const data = new FormData();
        for (const [name, value] of Object.entries(upload.fields)) data.append(name, value);
        data.append('file', file, file.name); // S3 requires the file field last.
        let response;
        try {
            // No Authorization header, cookies or access code is sent to S3.
            response = await fetchTimed(url.href, {
                method: 'POST', body: data, credentials: 'omit', redirect: 'error'
            }, 120000);
        } catch (_) {
            throw new Error(stop ? 'Upload stopped. No transcription start was requested by this page.'
                : 'S3 upload failed or timed out. Check the bucket CORS, signed-upload expiry and file size.');
        }
        if (!response.ok) throw new Error('S3 rejected the upload. Check file size, upload expiry and bucket permissions.');
    }
    function display(result) {
        status.textContent = result.message || result.status.replaceAll('_', ' ');
        if (result.status !== 'COMPLETED') return false;
        const transcript = result.result;
        el('transcript').textContent = transcript.text || 'No speech was detected in this file.';
        clearDownloadsOnly();
        const exports = {
            txt: [transcript.text, 'text/plain;charset=utf-8'],
            srt: [transcript.srt, 'application/x-subrip;charset=utf-8'],
            json: [JSON.stringify({ job_id: result.job_id, language: transcript.language,
                                   text: transcript.text, segments: transcript.segments }, null, 2),
                   'application/json;charset=utf-8']
        };
        for (const [kind, [text, type]] of Object.entries(exports)) {
            const url = URL.createObjectURL(new Blob([text], { type }));
            objectUrls.push(url);
            const link = el('download-' + kind);
            link.href = url;
            link.download = 'Vani_' + result.job_id + '.' + kind;
        }
        el('downloads').hidden = false;
        return true;
    }
    function clearDownloadsOnly() {
        for (const url of objectUrls) URL.revokeObjectURL(url);
        objectUrls = [];
    }
    async function wait(ms) {
        const end = Date.now() + ms;
        while (!stop && Date.now() < end) await new Promise(resolve => setTimeout(resolve, Math.min(250, end - Date.now())));
    }
    async function poll(code, initial) {
        const deadline = Date.now() + config.job_timeout_s * 1000;
        let result = initial, errors = 0;
        while (!stop) {
            if (result) {
                if (display(result) || ['FAILED', 'TIMED_OUT'].includes(result.status)) return;
                status.textContent = result.status === 'QUEUED' ? 'Queued for transcription…' : 'Transcribing audio…';
            }
            if (Date.now() >= deadline) {
                throw new Error('Waiting timed out. AWS may still process and bill this job; it was not cancelled.');
            }
            await wait((result ? config.poll_interval_s : 1) * 1000);
            if (stop) break;
            try {
                result = await api('/transcribe/' + encodeURIComponent(jobId), code);
                errors = 0;
            } catch (error) {
                if (stop) break;
                if (![404, 429, 503, 504, undefined].includes(error.status) || ++errors > 5) throw error;
                status.textContent = 'Status is temporarily unavailable. Checking the same job again…';
                await wait(Math.min(30000, Math.max(error.retryAfter * 1000, 1000 * 2 ** errors)));
                result = null;
            }
        }
        throw new Error('Stopped waiting. AWS may still process and bill this job. Use Check last job to resume.');
    }
    async function run(checkOnly) {
        if (busy || !config) return;
        const code = codeInput.value.trim();
        if (!code) { status.textContent = 'Enter the cloud access code supplied by the host.'; return; }
        const file = el('audio-file').files[0];
        if (!checkOnly) {
            if (!file || !/\.(mp3|wav|m4a|flac)$/i.test(file.name) || file.size < 1 || file.size > config.max_bytes) {
                status.textContent = 'Choose a nonempty supported audio file within the displayed size limit.'; return;
            }
            if (!el('consent').checked) { status.textContent = 'Confirm permission and the cloud-processing notice.'; return; }
        }
        codeInput.value = '';
        stop = false;
        setBusy(true);
        try {
            if (checkOnly) {
                status.textContent = 'Checking the same job…';
                await poll(code, await api('/transcribe/' + encodeURIComponent(jobId), code));
                return;
            }
            clearDownloads();
            status.textContent = 'Preparing a private upload…';
            const prepared = await api('/transcribe/upload', code, {
                filename: file.name, size_bytes: file.size,
                language: el('language').value, speakers: Number(el('speakers').value)
            });
            jobId = prepared.job_id;
            el('job-id').textContent = 'Job ID: ' + jobId;
            if (stop) throw new Error('Stopped before uploading.');
            status.textContent = 'Uploading directly to private S3 storage…';
            await sendFile(prepared.upload, file);
            if (stop) throw new Error('Stopped before requesting transcription.');
            status.textContent = 'Starting transcription…';
            let started;
            try { started = await api('/transcribe/start', code, { upload_ticket: prepared.upload_ticket }); }
            catch (error) {
                if (stop || ![503, 504, undefined].includes(error.status)) throw error;
                status.textContent = 'Start response was uncertain. Checking the same job without starting another…';
            }
            await poll(code, started);
        } catch (error) {
            status.textContent = error.message || 'Transcription is unavailable.';
        } finally {
            codeInput.value = '';
            setBusy(false);
        }
    }
    form.addEventListener('submit', event => { event.preventDefault(); void run(false); });
    el('check-status').addEventListener('click', () => { void run(true); });
    el('stop-waiting').addEventListener('click', () => {
        stop = true;
        if (controller) controller.abort();
        status.textContent = 'Stopping this page does not cancel an AWS job already submitted.';
    });
    window.addEventListener('beforeunload', () => {
        stop = true;
        if (controller) controller.abort();
        clearDownloadsOnly();
        codeInput.value = '';
    });
    (async () => {
        try {
            const response = await fetchTimed('/transcribe/config', { cache: 'no-store' }, 5000);
            const data = await response.json();
            if (!response.ok || !data.enabled) {
                el('availability').textContent = 'Audio uploads are disabled. AWS account eligibility and private storage must be verified before enabling.';
                return;
            }
            config = data;
            el('language').replaceChildren();
            for (const [value, label] of Object.entries(data.languages)) {
                const option = document.createElement('option');
                option.value = value; option.textContent = label; el('language').append(option);
            }
            el('language').value = 'auto';
            el('file-help').textContent = 'MP3, WAV, M4A or FLAC; maximum ' + (data.max_bytes / (1024 * 1024)) + ' MB.';
            el('availability').textContent = 'Cloud transcription is enabled in ' + data.region +
                '. Processing uses AWS services and may consume credits or incur charges.';
            setBusy(false);
        } catch (_) {
            el('availability').textContent = 'Upload configuration is unavailable. Live captions and local history remain accessible.';
        }
    })();
})();
