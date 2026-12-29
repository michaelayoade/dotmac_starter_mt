// Quick View: one shared dialog, opened from links carrying data-peek="kind:id".
// The list page stays mounted beneath it, so filters, page, selection and
// scroll survive. History entries are plain pushState entries that differ
// from the list address by the "peek" query parameter alone. A form in the panel
// works like one on a page: htmx and the other parts are told of the new content.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacQuickView = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const PEEK = /^([a-z_]{1,32}):([0-9A-Za-z_-]{1,64})$/;
    const TEXT = {loading: 'Loading', missing: 'Not available', failed: 'Could not load', retry: 'Retry',
        signedOut: 'You are signed out. Nothing was sent.'};

    function parsePeek(value) {
        const match = PEEK.exec(String(value || ''));
        return match ? {kind: match[1], id: match[2], ref: value} : null;
    }

    function parts(href, base) {
        const url = new URL(href, base || 'http://localhost/');
        return {url, peek: url.searchParams.get('peek')};
    }

    function withPeek(href, ref) {
        const {url} = parts(href);
        url.searchParams.set('peek', ref);
        return url.pathname + url.search + url.hash;
    }

    function withoutPeek(href) {
        const {url} = parts(href);
        url.searchParams.delete('peek');
        return url.pathname + url.search + url.hash;
    }

    function onlyPeekDiffers(a, b) {
        return a !== b && withoutPeek(a) === withoutPeek(b);
    }

    function isPlainClick(event) {
        return !event.defaultPrevented && (event.button === undefined || event.button === 0)
            && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey;
    }

    // env: {win, doc, dialog, fetchFn}. Everything else is found in the dialog.
    function createController(env) {
        const {win, doc, dialog, fetchFn} = env;
        const body = dialog.querySelector('[data-qv-body]');
        const peekUrl = dialog.getAttribute('data-peek-url') || '';
        const title = dialog.querySelector('[data-qv-title]');
        const openLink = dialog.querySelector('[data-qv-open]');
        const backButton = dialog.querySelector('[data-qv-back]');
        const closeButton = dialog.querySelector('[data-qv-close]');
        const state = {depth: 0, trigger: null, ref: null, region: null, current: null, token: 0, href: null};

        const here = () => win.location.pathname + win.location.search + win.location.hash;
        state.href = here();

        function setTitle(text) {
            title.textContent = text || '';
            const slot = dialog.querySelector('[data-qv-status-slot]');
            if (slot && !text) slot.textContent = '';
        }

        function showState(kind) {
            body.textContent = '';
            const box = doc.createElement('div');
            box.className = 'quick-view-state';
            // Signed out is said as for a form, in the message host's words.
            const host = kind === 'signedOut' ? doc.querySelector('[data-message-host]') : null;
            box.textContent = (host && host.getAttribute('data-signed-out')) || TEXT[kind];
            body.appendChild(box);
            if (kind === 'failed' || kind === 'signedOut') {
                const retry = doc.createElement('button');
                retry.type = 'button';
                retry.className = 'dmui-button';
                retry.setAttribute('data-qv-retry', '');
                retry.textContent = TEXT.retry;
                body.appendChild(retry);
            }
        }

        function focusHeading() {
            if (typeof title.focus === 'function') title.focus();
        }

        async function load(peek) {
            const token = ++state.token;
            state.current = peek;
            setTitle('');
            openLink.setAttribute('href', '#');
            showState('loading');
            backButton.hidden = state.depth < 2;
            let response;
            try {
                response = await fetchFn(peekUrl.replace('{kind}', peek.kind).replace('{id}', peek.id), {
                    headers: {'HX-Request': 'true'}, credentials: 'same-origin', cache: 'no-store',
                });
            } catch (error) {
                if (token === state.token) { showState('failed'); focusHeading(); }
                return;
            }
            if (token !== state.token) return;
            if (response.status === 404) { showState('missing'); setTitle(TEXT.missing); focusHeading(); return; }
            if (response.headers && response.headers.get('X-Error-Code') === 'signed_out') { showState('signedOut'); focusHeading(); return; }
            // A redirect is the sign-in page, never a record.
            if (!response.ok || response.redirected) { showState('failed'); focusHeading(); return; }
            const html = await response.text();
            if (token !== state.token) return;
            body.innerHTML = html;
            const record = body.querySelector('[data-qv-record]');
            setTitle(record ? record.getAttribute('data-qv-title-text') : '');
            // The status badge sits on the title's line, in the header.
            const slot = dialog.querySelector('[data-qv-status-slot]');
            const badge = body.querySelector('[data-qv-status]');
            if (slot) { slot.textContent = ''; if (badge) slot.appendChild(badge); }
            if (record && record.getAttribute('data-qv-href')) {
                openLink.setAttribute('href', record.getAttribute('data-qv-href'));
            }
            // Record actions (Edit, New ticket) sit beside "Open full record".
            if (win.htmx) win.htmx.process(body);
            if (win.CustomEvent) doc.dispatchEvent(new win.CustomEvent('dotmac:panel-loaded', {detail: {body}}));
            if (typeof dialog.querySelectorAll === 'function') dialog.querySelectorAll('[data-qv-extra-live]').forEach((node) => node.remove());
            if (typeof body.querySelectorAll === 'function') body.querySelectorAll('[data-qv-extra]').forEach((node) => {
                node.removeAttribute('data-qv-extra');
                node.setAttribute('data-qv-extra-live', '');
                openLink.parentNode.insertBefore(node, openLink);
            });
            focusHeading();
        }

        function showDialog() {
            if (!dialog.open) dialog.showModal();
        }

        function open(peek, trigger) {
            if (!dialog.open) {
                state.trigger = trigger || null;
                state.ref = peek.ref || null;
                state.region = trigger && trigger.closest ? trigger.closest('[data-list-refresh]') : null;
                state.depth = 0;
                state.href = here();
            }
            showDialog();
            state.depth += 1;
            win.history.pushState({quickView: true, depth: state.depth}, '', withPeek(here(), peek.ref));
            state.href = here();
            return load(peek);
        }

        // The record that opened the panel, found again by what it stands for: a list that
        // refreshed in place replaced the link itself, so the link in hand may be gone.
        function sameRecord(ref) {
            if (!ref) return null;
            const links = doc.querySelectorAll('a[data-peek]');
            for (const link of links) {
                if (link.getAttribute('data-peek') !== ref || dialog.contains(link)) continue;
                const menu = typeof link.closest === 'function' ? link.closest('[data-row-menu]') : null;
                return (menu && menu.querySelector('summary')) || link;
            }
            return null;
        }

        function focusIn(el) {
            if (!el || typeof el.focus !== 'function') return false;
            if (!el.hasAttribute('tabindex') && !/^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY)$/.test(el.tagName)) el.setAttribute('tabindex', '-1');
            el.focus();
            return doc.activeElement === el;
        }

        // Focus goes back to the record that opened the panel; if that record is gone, to the
        // list it was in; failing that, to the page heading.
        function restoreFocus() {
            const trigger = state.trigger;
            const ref = state.ref;
            state.trigger = null;
            state.ref = null;
            if (trigger && doc.contains(trigger) && focusIn(trigger)) return;
            if (focusIn(sameRecord(ref))) return;
            if (focusIn(state.region && doc.contains(state.region) ? state.region : doc.querySelector('[data-list-refresh]'))) return;
            const heading = doc.querySelector('#main-content h1') || doc.querySelector('h1');
            focusIn(heading);
        }

        function closeDialog() {
            state.token += 1;
            state.current = null;
            if (dialog.open) dialog.close();
            state.depth = 0;
            restoreFocus();
        }

        // Close, Esc: go back to the list entry. Entries we pushed are unwound
        // with history.go; a panel opened from a pasted address drops "peek".
        function requestClose() {
            if (state.depth > 0) {
                win.history.go(-state.depth);
            } else {
                win.history.replaceState(win.history.state, '', withoutPeek(here()));
                state.href = here();
                closeDialog();
            }
        }

        function onPopState(event) {
            const next = here();
            if (!onlyPeekDiffers(state.href, next)) {
                // Some other navigation: leave it to the page, just drop the panel.
                if (dialog.open) closeDialog();
                state.href = next;
                return;
            }
            // Only the panel changed: HTMX must not restore a page snapshot.
            event.stopImmediatePropagation();
            state.href = next;
            const peek = parsePeek(parts(next).peek);
            if (!peek) { closeDialog(); return; }
            const entry = event.state;
            state.depth = entry && entry.quickView ? entry.depth : 0;
            showDialog();
            load(peek);
        }

        function onDocumentClick(event) {
            const link = event.target && event.target.closest ? event.target.closest('a[data-peek]') : null;
            if (!link || !isPlainClick(event)) return;
            const peek = parsePeek(link.getAttribute('data-peek'));
            if (!peek) return;
            event.preventDefault();
            // An item of a row menu goes away with its menu: focus returns to the menu's button.
            const menu = link.closest('[data-row-menu]');
            if (menu) menu.removeAttribute('open');
            const opener = menu ? menu.querySelector('summary') || link : link;
            open(peek, dialog.contains(link) ? state.trigger : opener);
        }

        function onDialogClick(event) {
            const target = event.target;
            if (!target || !target.closest) return;
            if (target.closest('[data-qv-close]')) { requestClose(); return; }
            if (target.closest('[data-qv-back]')) { win.history.back(); return; }
            if (target.closest('[data-qv-retry]')) { if (state.current) load(state.current); return; }
            const link = target.closest('a[href]');
            if (link && !link.hasAttribute('data-peek') && !link.hasAttribute('data-qv-open') && isPlainClick(event)) {
                // A count or list link: leave the panel; browser Back returns to it.
                closeDialog();
            }
        }

        function onCancel(event) {
            event.preventDefault();
            requestClose();
        }

        function init() {
            const peek = parsePeek(parts(here()).peek);
            if (peek) { state.depth = 0; showDialog(); load(peek); }
        }

        win.addEventListener('popstate', onPopState, true);
        doc.addEventListener('click', onDocumentClick);
        dialog.addEventListener('click', onDialogClick);
        dialog.addEventListener('cancel', onCancel);
        return {state, open, requestClose, init, onPopState, load};
    }

    function mount(win) {
        const dialog = win.document.getElementById('quick-view');
        // Without the shared dialog, links stay ordinary links.
        if (!dialog || typeof dialog.showModal !== 'function' || !dialog.getAttribute('data-peek-url')) return null;
        const controller = createController({
            win, doc: win.document, dialog, fetchFn: async (...args) => {
                // An ended sign-in is said by the panel itself.
                if (win.DotmacSignIn) await win.DotmacSignIn.ready();
                return win.fetch(...args);
            },
        });
        controller.init();
        return controller;
    }

    return {parsePeek, withPeek, withoutPeek, onlyPeekDiffers, isPlainClick, createController, mount};
}));
