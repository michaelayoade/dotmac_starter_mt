// A sign-in that an app renews at an address of its own: before a page sends
// something, the sign-in is renewed there if it has run out. The app hands over
// the address, the name of its form-token cookie and the seconds left, on the
// script tag; without an address this file does nothing. Nothing is renewed on a
// timer: an open page nobody uses does not keep a sign-in alive.
//
// The address answers a POST: 2xx renewed (X-Session-Expires-At: epoch seconds),
// anything else not renewed. Then nothing is sent and what was typed stays.
//
// One renewal at a time across tabs, because an app may treat a renewal token
// used twice as stolen. LOCK and RESULT are fixed names: a script of the app that
// renews on its own pages takes the same lock and leaves the same result.
(function (root, factory) {
    const script = root.document && root.document.currentScript;
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else root.DotmacSignIn = api.mount(root, script);
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const LOCK = 'dotmac.sessionRefresh.lock.v1';
    const RESULT = 'dotmac.sessionRefresh.result.v1';
    const LEAD_MS = 60 * 1000;
    const RECENT_MS = 2 * 1000;

    function cookie(doc, name) {
        const found = String(doc.cookie || '').split('; ').find((part) => part.startsWith(name + '='));
        return found ? decodeURIComponent(found.slice(name.length + 1)) : '';
    }

    // env: {win, doc, url, cookieName, secondsLeft}
    function createRenewal(env) {
        const {win, doc} = env;
        const now = () => win.Date.now();
        let goodUntil = now() + env.secondsLeft * 1000;
        let running = null;
        let ended = false;

        function lastResult() {
            try { return JSON.parse(win.localStorage.getItem(RESULT)) || {}; } catch (error) { return {}; }
        }

        // The page's clock can differ from the server's: only the time left counts.
        function readExpiry(response) {
            const expires = Number(response.headers.get('X-Session-Expires-At')) * 1000;
            const sent = Date.parse(response.headers.get('Date') || '') || now();
            return expires > 0 ? now() + (expires - sent) : now() + LEAD_MS * 2;
        }

        async function renew() {
            // Another tab may have renewed while this one waited for the lock.
            const other = lastResult();
            if (Number(other.goodUntil) - now() > LEAD_MS) { goodUntil = Number(other.goodUntil); return 'renewed'; }
            if (other.status >= 200 && other.status < 300 && now() - Number(other.completedAt) < RECENT_MS) return 'renewed';
            let response;
            try {
                // Never cut off, not even by leaving the page: the app has then renewed and
                // the browser would keep the used token.
                response = await win.fetch(env.url, {
                    method: 'POST', cache: 'no-store', credentials: 'same-origin', redirect: 'error', keepalive: true,
                    headers: {'X-CSRF-Token': cookie(doc, env.cookieName), 'X-Session-Refresh': 'true'},
                });
            } catch (error) {
                return 'failed';
            }
            if (!response.ok) return response.status === 401 || response.status === 403 ? 'ended' : 'failed';
            goodUntil = readExpiry(response);
            try {
                win.localStorage.setItem(RESULT, JSON.stringify({
                    completedAt: now(), status: response.status, goodUntil,
                    expiresAt: Number(response.headers.get('X-Session-Expires-At')) || 0,
                    redirectTo: null, terminal: false, reload: false,
                }));
            } catch (error) { /* A full or closed storage: the other tabs renew themselves. */ }
            return 'renewed';
        }

        const due = () => goodUntil - now() <= LEAD_MS;

        // 'renewed', 'ended' or 'failed'. Requests of this page share one renewal.
        function ready() {
            if (!due()) return Promise.resolve('renewed');
            if (!running) {
                const locks = win.navigator && win.navigator.locks;
                running = (locks ? locks.request(LOCK, renew) : renew())
                    .catch(() => 'failed').then((outcome) => {
                        running = null;
                        ended = outcome === 'ended';
                        return outcome;
                    });
            }
            return running;
        }

        // The words are the message host's.
        function refuse(outcome) {
            const host = doc.querySelector('[data-message-host]');
            const text = host ? host.getAttribute(outcome === 'ended' ? 'data-signed-out' : 'data-failed') : '';
            doc.dispatchEvent(new win.CustomEvent('dotmac:message', {detail: {tone: 'negative', text}}));
        }

        // Before every other listener, so that each sees the form once: when it is sent.
        const waiting = new WeakSet();
        const passed = new WeakSet();
        function onSubmit(event) {
            const form = event.target;
            if (passed.delete(form)) return;
            const by = event.submitter;
            const method = (by && by.getAttribute('formmethod')) || form.getAttribute('method') || 'get';
            if (method.toLowerCase() !== 'post' || !due()) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            if (waiting.has(form)) return;
            waiting.add(form);
            ready().then((outcome) => {
                waiting.delete(form);
                if (outcome !== 'renewed') { refuse(outcome); return; }
                passed.add(form);
                form.requestSubmit(by || undefined);
                passed.delete(form);
            });
        }

        function onRequest(event) {
            if (event.defaultPrevented || !due()) return;
            event.preventDefault();
            // Said once: typing on does not ask again, sending the form does.
            if (ended) return;
            ready().then((outcome) => {
                if (outcome === 'renewed') event.detail.issueRequest(false);
                else refuse(outcome);
            });
        }

        win.addEventListener('submit', onSubmit, true);
        doc.addEventListener('htmx:confirm', onRequest);
        return {ready, due, refuse, onSubmit, onRequest};
    }

    function mount(win, script) {
        const url = script && script.getAttribute('data-renew-url');
        if (!url) return null;
        return createRenewal({
            win, doc: win.document, url,
            cookieName: script.getAttribute('data-renew-cookie') || '',
            secondsLeft: Number(script.getAttribute('data-seconds-left')) || 0,
        });
    }

    return {LOCK, RESULT, cookie, createRenewal, mount};
}));
