// In-place refresh for a list region. Links and forms inside [data-list-refresh]
// keep working without this file. With it, a filter, tab, sort or page change
// fetches the same address and replaces only the [data-list-part] elements:
// the filter form keeps its typed text and focus, the address is updated, a
// spinner shows only after a short delay, and a failure keeps the last result.
// Words are read from the markup; none live here.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacListRefresh = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const DEFAULT_DELAY = 300;
    const DEFAULT_LIVE = 300;

    function delayOf(region) {
        const raw = region.getAttribute('data-delay-ms');
        const n = raw === null || raw === '' ? NaN : Number(raw);
        return Number.isFinite(n) && n >= 0 ? n : DEFAULT_DELAY;
    }

    function isPlainClick(event) {
        return !event.defaultPrevented && (event.button === undefined || event.button === 0)
            && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey;
    }

    // A link refreshes in place only when it stays on this page: same origin and path.
    function sameList(href, location) {
        let url;
        try { url = new URL(href, location.href || 'http://localhost/'); } catch (error) { return null; }
        const here = new URL(location.href || 'http://localhost/');
        if (url.origin !== here.origin || url.pathname !== here.pathname) return null;
        return url.pathname + url.search;
    }

    function linkTarget(anchor, location) {
        if (!anchor || anchor.getAttribute('target') || anchor.hasAttribute('download')
            || anchor.hasAttribute('data-no-refresh') || anchor.getAttribute('aria-disabled') === 'true') return null;
        const href = anchor.getAttribute('href');
        if (!href || href.charAt(0) === '#') return null;
        return sameList(href, location);
    }

    // A GET form becomes its address; any other method is left to the browser.
    function formTarget(form, location, entries) {
        if (String(form.getAttribute('method') || 'get').toLowerCase() !== 'get') return null;
        const base = sameList(form.getAttribute('action') || location.pathname, location);
        if (base === null) return null;
        const url = new URL(base, location.href || 'http://localhost/');
        url.search = '';
        entries.forEach(([k, v]) => { if (v !== '') url.searchParams.append(k, v); });
        return url.pathname + url.search;
    }

    // How to find the focused control again in the new part.
    function focusKey(el) {
        if (!el || typeof el.getAttribute !== 'function') return null;
        return el.getAttribute('data-focus-key') || el.getAttribute('id') || null;
    }

    // A record link is found again by the record it opens (the refresh replaced the element).
    function recordKey(el) {
        return el && typeof el.getAttribute === 'function' ? el.getAttribute('data-peek') : null;
    }

    function partsByName(region) {
        const map = {};
        region.querySelectorAll('[data-list-part]').forEach((p) => { map[p.getAttribute('data-list-part')] = p; });
        return map;
    }

    // Replace every named part, or none: a response that lacks one is a failure.
    function swapParts(region, fresh) {
        const have = partsByName(region);
        const want = partsByName(fresh);
        const names = Object.keys(have);
        if (names.length === 0 || names.some((n) => !want[n])) return false;
        names.forEach((n) => { have[n].replaceWith(want[n]); });
        return true;
    }

    // The list's form is not swapped, so it takes the new page's values: hidden
    // state (sort, page size) and, unless the refresh comes from typing, the
    // fields. While typing, the fields are the person's: the server's answer may
    // have trimmed them. A field changed since the request was sent is kept too.
    function fieldsOf(scope) {
        const form = scope.querySelector('form[data-list-form]');
        return form ? Array.from(form.querySelectorAll('input, select, textarea')) : [];
    }

    const isBox = (field) => field.type === 'checkbox' || field.type === 'radio';
    const readField = (field) => (isBox(field) ? field.checked : field.value);

    function copyForm(region, fresh, sent, mode) {
        const form = region.querySelector('form[data-list-form]');
        if (!form || !fresh.querySelector('form[data-list-form]')) return;
        const have = fieldsOf(region);
        const want = fieldsOf(fresh);
        have.filter((f) => f.type === 'hidden').forEach((f) => f.remove());
        want.filter((f) => f.type === 'hidden').reverse().forEach((f) => form.prepend(f));
        if (mode === 'replace') return;
        have.filter((f) => f.type !== 'hidden' && f.name).forEach((field) => {
            const next = want.find((f) => f.name === field.name && (!isBox(field) || f.value === field.value));
            if (!next || (sent.has(field) && sent.get(field) !== readField(field))) return;
            if (isBox(field)) field.checked = next.checked;
            else field.value = next.value;
        });
    }

    function restoreFocus(region, key, wasInPart, record) {
        if (!wasInPart) return;
        let target = null;
        if (record) {
            region.querySelectorAll('[data-peek]').forEach((n) => { if (!target && n.getAttribute('data-peek') === record) target = n; });
        }
        if (!target && key) {
            target = region.querySelector('[data-focus-key="' + key + '"]') || region.querySelector('#' + key);
        }
        if (!target) target = region.querySelector('[data-list-part]');
        if (target && typeof target.focus === 'function') target.focus();
    }

    function show(node, on) { if (node) { if (on) node.removeAttribute('hidden'); else node.setAttribute('hidden', ''); } }

    // env: {win, doc, fetchFn, parse, timers}
    function createController(env) {
        const {win, doc, fetchFn, parse, timers} = env;
        const region = env.region;
        const busy = region.querySelector('[data-list-busy]');
        const failed = region.querySelector('[data-list-failed]');
        const announce = region.querySelector('[data-list-announce]');
        const state = {token: 0, abort: null, spinner: null, last: null, shown: null};

        const here = () => win.location.pathname + win.location.search;
        state.shown = here();

        function finish(token) {
            if (token !== state.token) return false;
            if (state.spinner !== null) { timers.clear(state.spinner); state.spinner = null; }
            show(busy, false);
            region.setAttribute('aria-busy', 'false');
            return true;
        }

        function fail(token) {
            if (!finish(token)) return;
            show(failed, true);
        }

        // mode: 'push' for a deliberate change, 'replace' while typing, 'none' for Back and Forward.
        async function go(target, mode) {
            state.token += 1;
            const token = state.token;
            state.last = {target, mode};
            const sent = new Map(fieldsOf(region).map((f) => [f, readField(f)]));
            if (state.abort && typeof state.abort.abort === 'function') state.abort.abort();
            state.abort = typeof env.makeAbort === 'function' ? env.makeAbort() : null;
            region.setAttribute('aria-busy', 'true');
            show(failed, false);
            if (state.spinner !== null) timers.clear(state.spinner);
            state.spinner = timers.set(() => { if (token === state.token) show(busy, true); }, delayOf(region));
            let response;
            try {
                response = await fetchFn(target, {
                    headers: {'X-Requested-With': 'dotmac-list-refresh', Accept: 'text/html'},
                    credentials: 'same-origin',
                    signal: state.abort ? state.abort.signal : undefined,
                });
            } catch (error) {
                if (error && error.name === 'AbortError') return;
                fail(token);
                return;
            }
            if (token !== state.token) return; // a newer request owns the region
            // Sent somewhere else (the sign-in page): follow it in full, never swap it in.
            if (response.redirected && sameList(response.url, win.location) === null) {
                win.location.assign(target);
                return;
            }
            if (!response.ok) { fail(token); return; }
            let fresh;
            try {
                const next = parse(await response.text());
                fresh = next.querySelector('#' + region.getAttribute('id'));
                if (token !== state.token) return;
                if (!fresh) { fail(token); return; }
                const active = doc.activeElement;
                const wasInPart = !!(active && typeof active.closest === 'function' && active.closest('[data-list-part]'));
                const key = focusKey(active);
                const record = recordKey(active);
                if (!swapParts(region, fresh)) { fail(token); return; }
                copyForm(region, fresh, sent, mode);
                restoreFocus(region, key, wasInPart, record);
                if (next.title) doc.title = next.title;
            } catch (error) {
                fail(token);
                return;
            }
            if (!finish(token)) return;
            state.shown = target;
            if (mode === 'push') win.history.pushState({listRefresh: true}, '', target);
            else if (mode === 'replace') win.history.replaceState({listRefresh: true}, '', target);
            const text = region.querySelector('[data-list-empty-text]');
            if (announce) announce.textContent = text ? text.textContent : '';
            doc.dispatchEvent(new win.CustomEvent('dotmac:list-refreshed', {detail: {region}}));
        }

        function onClick(event) {
            if (!isPlainClick(event)) return;
            const anchor = event.target && typeof event.target.closest === 'function' ? event.target.closest('a[href]') : null;
            if (!anchor || !region.contains(anchor)) return;
            if (anchor.hasAttribute('data-search-clear')) {
                // The field is not swapped on refresh, so empty it and search again.
                const form = anchor.closest('form[data-list-form]');
                const input = form.querySelector('[data-filter-query]');
                event.preventDefault();
                if (state.live) timers.clear(state.live);
                input.value = '';
                input.focus();
                form.setAttribute('data-live-submit', 'true');
                form.requestSubmit();
                return;
            }
            if (anchor.hasAttribute('data-list-again')) {
                event.preventDefault();
                if (state.last) go(state.last.target, state.last.mode);
                return;
            }
            const target = linkTarget(anchor, win.location);
            if (target === null) return;
            event.preventDefault();
            go(target, 'push');
        }

        function onSubmit(event) {
            const form = event.target;
            if (!form || !region.contains(form) || !form.hasAttribute('data-list-form')) return;
            const target = formTarget(form, win.location, Array.from(new win.FormData(form).entries()));
            if (target === null) return;
            event.preventDefault();
            const live = form.getAttribute('data-live-submit') === 'true';
            form.removeAttribute('data-live-submit');
            go(target, live ? 'replace' : 'push');
        }

        // Typing in a live field submits the form after a short pause, replacing the entry.
        function onInput(event) {
            const input = event.target;
            if (!input || typeof input.closest !== 'function' || !input.hasAttribute('data-list-live')) return;
            const form = input.closest('form[data-list-form]');
            if (!form || !region.contains(form)) return;
            const ms = Number(input.getAttribute('data-live-ms'));
            if (state.live) timers.clear(state.live);
            state.live = timers.set(() => {
                form.setAttribute('data-live-submit', 'true');
                form.requestSubmit();
            }, Number.isFinite(ms) && ms >= 0 ? ms : DEFAULT_LIVE);
        }

        // Opening or closing a record preview only adds or drops "peek": the list is unchanged.
        function withoutPeek(u) {
            const url = new URL(u, 'http://x');
            url.searchParams.delete('peek');
            return url.pathname + url.search;
        }
        function onPop() {
            const now = here();
            if (state.shown !== undefined && state.shown !== null && withoutPeek(now) === withoutPeek(state.shown)) { state.shown = now; return; }
            go(now, 'none');
        }

        doc.addEventListener('click', onClick);
        doc.addEventListener('submit', onSubmit);
        doc.addEventListener('input', onInput);
        win.addEventListener('popstate', onPop);
        // A record of the list was changed on this page (in the side panel).
        doc.addEventListener('dotmac:list-changed', () => go(here(), 'none'));
        return {go, onClick, onSubmit, onInput, onPop, state};
    }

    function mount(win) {
        const doc = win.document;
        const parser = new win.DOMParser();
        doc.querySelectorAll('[data-list-refresh]').forEach((region) => {
            createController({
                win, doc, region,
                fetchFn: (url, init) => win.fetch(url, init),
                parse: (text) => parser.parseFromString(text, 'text/html'),
                timers: {set: (fn, ms) => win.setTimeout(fn, ms), clear: (id) => win.clearTimeout(id)},
                makeAbort: () => new win.AbortController(),
            });
        });
    }

    return {mount, createController, sameList, linkTarget, formTarget, swapParts, copyForm, partsByName, focusKey, recordKey, delayOf, isPlainClick, restoreFocus};
}));
