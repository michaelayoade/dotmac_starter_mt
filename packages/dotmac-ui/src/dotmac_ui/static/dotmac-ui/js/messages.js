// Message host: success, info and warnings leave by themselves after the time
// the host declares (data-leave-ms); errors stay until dismissed. Everything
// works without this file: the messages are markup on the page. Words are read
// from the markup; none live here. Other scripts add a message by dispatching
// 'dotmac:message' on the document with {detail: {tone, text}}. A request htmx
// sent and the server refused is said here too; the page keeps what was typed.
// A refusal or outcome drawn in the page itself is brought into view.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacMessages = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root.document, root));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const STAYING = ['negative'];
    const TONES = ['positive', 'info', 'warning', 'negative'];
    const MAX = 5;

    function stays(tone) { return STAYING.indexOf(tone) !== -1; }

    // How long a message of this tone stays before it leaves; null means it stays.
    function leaveDelay(tone, host) {
        if (stays(tone)) return null;
        const ms = Number(host.getAttribute('data-leave-ms'));
        return Number.isFinite(ms) && ms > 0 ? ms : null;
    }

    function dismiss(node, host) {
        const next = node.nextElementSibling || node.previousElementSibling;
        const hadFocus = typeof node.contains === 'function' && node.ownerDocument
            && node.contains(node.ownerDocument.activeElement);
        node.remove();
        // Focus never falls to the page top: it moves to a neighbour or the host.
        if (hadFocus) {
            const target = next && next.querySelector ? next.querySelector('[data-message-dismiss]') : null;
            (target || host).focus();
        }
    }

    // Arm the timer of one message. Hover or focus inside pauses it; leaving restarts it.
    function arm(node, host, timers) {
        const ms = leaveDelay(node.getAttribute('data-tone'), host);
        if (ms === null) return;
        let id = null;
        const start = () => { stop(); id = timers.set(() => dismiss(node, host), ms); };
        const stop = () => { if (id !== null) { timers.clear(id); id = null; } };
        ['mouseenter', 'focusin'].forEach((t) => node.addEventListener(t, stop));
        ['mouseleave', 'focusout'].forEach((t) => node.addEventListener(t, start));
        start();
    }

    function wire(node, host, timers) {
        const button = node.querySelector('[data-message-dismiss]');
        if (button) button.addEventListener('click', () => dismiss(node, host));
        node.addEventListener('keydown', (event) => {
            if (event.key === 'Escape') dismiss(node, host);
        });
        arm(node, host, timers);
    }

    // Add one message. A repeat of one already shown is not added twice.
    function push(host, message, doc, timers) {
        const tone = TONES.indexOf(message.tone) !== -1 ? message.tone : 'info';
        const text = String(message.text || '').trim();
        if (!text) return null;
        const shown = Array.from(host.querySelectorAll('[data-message]'));
        const same = (n) => {
            const span = n.querySelector('.dmui-message__text');
            return n.getAttribute('data-tone') === tone && span && span.textContent === text;
        };
        if (shown.some(same)) return null;
        const node = doc.createElement('p');
        node.className = 'dmui-message dmui-message--' + tone;
        node.setAttribute('role', tone === 'negative' ? 'alert' : 'status');
        node.setAttribute('data-message', '');
        node.setAttribute('data-tone', tone);
        const span = doc.createElement('span');
        span.className = 'dmui-message__text';
        span.textContent = text;
        const button = doc.createElement('button');
        button.type = 'button';
        button.className = 'dmui-message__dismiss';
        button.setAttribute('aria-label', host.getAttribute('data-dismiss-label') || '');
        button.setAttribute('data-message-dismiss', '');
        button.textContent = '\u00d7';
        node.appendChild(span);
        node.appendChild(button);
        host.appendChild(node);
        // Keep the host short: the oldest message that leaves by itself goes first.
        const all = Array.from(host.querySelectorAll('[data-message]'));
        for (let i = 0; all.length - i > MAX && i < all.length; i += 1) {
            if (!stays(all[i].getAttribute('data-tone'))) all[i].remove();
        }
        wire(node, host, timers);
        return node;
    }

    // What to say about a refused request: never the answer's own text.
    function refusal(host, xhr) {
        const status = xhr ? xhr.status : 0;
        const code = status ? xhr.getResponseHeader('X-Error-Code') : null;
        let word = 'data-failed';
        if (code === 'csrf_failed') word = 'data-expired';
        else if (code === 'signed_out') word = 'data-signed-out';
        else if (status === 401 || status === 403) word = 'data-forbidden';
        else if (status === 400 || status === 409 || status === 422) word = 'data-invalid';
        return host.getAttribute(word) || '';
    }

    // After a save: why it was refused, or what came of it, is brought into view.
    function bringIntoView(event) {
        const sent = (event.detail || {}).requestConfig;
        if (!sent || sent.verb === 'get' || !event.target.querySelector) return;
        const said = event.target.querySelector('[aria-invalid="true"]')
            || event.target.querySelector('[role="alert"]:not(:empty), [data-outcome]');
        if (!said) return;
        said.scrollIntoView({block: 'center'});
        said.focus({preventScroll: true});
    }

    // While a dialog is open the rest of the page cannot be read: it holds the messages.
    function hostIn(doc, host) {
        const dialog = doc.querySelector('dialog[open]');
        if (!dialog || dialog.contains(host)) return host;
        let own = dialog.querySelector('[data-message-host]');
        if (!own) {
            own = host.cloneNode(false);
            dialog.prepend(own);
        }
        return own;
    }

    function mount(doc, win) {
        doc.addEventListener('htmx:afterSettle', bringIntoView);
        const host = doc.querySelector('[data-message-host]');
        if (!host) return null;
        const timers = {
            set: (fn, ms) => (win || globalThis).setTimeout(fn, ms),
            clear: (id) => (win || globalThis).clearTimeout(id),
        };
        if (host.getAttribute('tabindex') === null) host.setAttribute('tabindex', '-1');
        host.querySelectorAll('[data-message]').forEach((n) => wire(n, host, timers));
        doc.addEventListener('dotmac:message', (event) => push(hostIn(doc, host), event.detail || {}, doc, timers));
        ['htmx:responseError', 'htmx:sendError', 'htmx:timeout'].forEach((name) =>
            doc.addEventListener(name, (event) => push(hostIn(doc, host), {
                tone: 'negative', text: refusal(host, (event.detail || {}).xhr),
            }, doc, timers)));
        return host;
    }

    return {mount, push, leaveDelay, dismiss, arm, wire, refusal, bringIntoView, hostIn};
}));
