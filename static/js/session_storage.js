// Optional cloud snapshots. Access codes and presigned URLs are never persisted.
(function () {
    let busy = false;
    async function request(path, options = {}, timeout = 35000) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeout);
        try {
            const response = await fetch(path, { ...options, signal: controller.signal, cache: 'no-store' });
            const data = await response.json();
            if (!response.ok) {
                const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join('; ') : data.detail;
                throw new Error(typeof detail === 'string' ? detail : 'Cloud storage is unavailable.');
            }
            return data;
        } catch (error) {
            if (error.name === 'AbortError') throw new Error('Cloud request timed out. A save may have completed; your local copy is safe.');
            throw error;
        } finally {
            clearTimeout(timer);
        }
    }

    function downloads(result) {
        const body = document.createElement('div');
        const note = document.createElement('p');
        note.textContent = 'Cloud snapshot saved. These private links work for up to ' + result.expires_in +
            ' seconds. The files remain in storage after the links expire.';
        body.append(note);
        for (const kind of ['transcript', 'summary']) {
            const url = new URL(result.downloads[kind]);
            if (url.protocol !== 'https:') throw new Error('Cloud storage returned an invalid download link.');
            const row = document.createElement('p');
            const link = document.createElement('a');
            link.href = url.href;
            link.textContent = 'Download ' + kind + ' JSON';
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            link.referrerPolicy = 'no-referrer';
            row.append(link);
            body.append(row);
        }
        const id = document.createElement('p');
        id.textContent = 'Session ID: ' + result.session_id;
        body.append(id);
        Vani.openModal('Cloud downloads', body, [
            { label: 'Refresh links', onClick: () => authorize('Refresh cloud links', code =>
                request('/sessions/' + encodeURIComponent(result.session_id) + '/downloads', {
                    headers: { Authorization: 'Bearer ' + code }
                })) },
            { label: 'Close', onClick: close => close() }
        ]);
    }

    function authorize(title, operation, onSaved) {
        if (busy) { Vani.toast('A cloud request is already running.'); return; }
        const body = document.createElement('div');
        const note = document.createElement('p');
        note.textContent = title === 'Save snapshot to cloud'
            ? 'This uploads the transcript, summary and session details to private cloud storage. Your local copy stays here.'
            : 'Enter the cloud access code to create fresh download links.';
        const label = document.createElement('label');
        label.textContent = 'Cloud access code (not an AWS key)';
        const input = document.createElement('input');
        input.type = 'password';
        input.autocomplete = 'off';
        input.style.width = '100%';
        label.append(input);
        const status = document.createElement('p');
        status.setAttribute('role', 'status');
        body.append(note, label, status);
        Vani.openModal(title, body, [
            { label: 'Cancel', onClick: close => close() },
            { label: title === 'Save snapshot to cloud' ? 'Save snapshot' : 'Get links', kind: 'primary',
              onClick: async () => {
                if (busy) return;
                const code = input.value.trim();
                if (!code) { status.textContent = 'Enter the cloud access code supplied by the host.'; return; }
                input.value = '';
                busy = true;
                status.textContent = 'Working… your local copy is safe. Closing this dialog will not cancel a save already in progress.';
                try {
                    const result = await operation(code);
                    if (onSaved) onSaved({ sessionId: result.session_id, savedAt: new Date().toISOString() });
                    downloads(result);
                } catch (error) {
                    status.textContent = error.message || 'Cloud storage is unavailable. Your local copy is safe.';
                } finally {
                    busy = false;
                }
              } }
        ]);
    }

    window.VaniCloud = {
        async init(button) {
            try {
                const config = await request('/storage/config', {}, 3000);
                if (config.enabled && button) { button.hidden = false; button.style.removeProperty('display'); }
            } catch (_) { /* Cloud setup must never prevent live captions or local Save. */ }
        },
        save(session, onSaved) {
            authorize('Save snapshot to cloud', code => request('/sessions', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + code },
                body: JSON.stringify({
                    full_text: session.text, summary: session.summary || '',
                    summary_source: session.summarySource || null,
                    local_session_id: session.id || '', room: session.room || '',
                    language: session.language || '', host: session.host || '',
                    started_at: session.startedAt || null
                })
            }), onSaved);
        },
        download(sessionId) {
            authorize('Refresh cloud links', code =>
                request('/sessions/' + encodeURIComponent(sessionId) + '/downloads', {
                    headers: { Authorization: 'Bearer ' + code }
                }));
        }
    };
})();
