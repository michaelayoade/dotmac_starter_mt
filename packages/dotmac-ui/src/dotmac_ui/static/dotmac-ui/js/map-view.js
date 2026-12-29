// The map behind `map_view`. Without this file, or without Leaflet, the list and
// the position fields still work. Every text is set as text, never as markup.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacMapView = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root.document));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const KINDS = ['points', 'lines', 'areas'];

    function isPosition(lat, lng) {
        return Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 90 && Math.abs(lng) <= 180;
    }

    // A link from the data is followed only when it stays on this app.
    function isLocalPath(href) {
        return typeof href === 'string' && /^\/(?![\/\\])/.test(href);
    }

    function readNumber(input) {
        return input.value.trim() === '' ? NaN : Number(input.value);
    }

    function entries(features) {
        const out = [];
        KINDS.forEach((kind) => ((features && features[kind]) || []).forEach((item) => {
            out.push({ key: kind + ':' + item.id, kind, item });
        }));
        return out;
    }

    function latLngs(entry) {
        const item = entry.item;
        if (entry.kind === 'points') return isPosition(item.lat, item.lng) ? [[item.lat, item.lng]] : [];
        if (entry.kind === 'lines') return [].concat(...(item.parts || []));
        return item.ring || [];
    }

    function positionText(entry, word) {
        if (entry.kind === 'points') {
            return isPosition(entry.item.lat, entry.item.lng) ? entry.item.lat.toFixed(5) + ', ' + entry.item.lng.toFixed(5) : '';
        }
        return word.replace('{count}', String(latLngs(entry).length));
    }

    // Which drawn things to add, move and remove. Unchanged ones are left alone.
    function changes(previous, next) {
        const add = [], move = [], restyle = [], seen = new Set();
        next.forEach((entry) => {
            seen.add(entry.key);
            const old = previous.get(entry.key);
            if (!old) { add.push(entry); return; }
            const where = (e) => JSON.stringify(e.kind === 'lines' ? e.item.parts : latLngs(e));
            if (where(old) !== where(entry)) move.push(entry);
            if (old.item.tone !== entry.item.tone || old.item.shape !== entry.item.shape) restyle.push(entry);
        });
        const remove = Array.from(previous.keys()).filter((key) => !seen.has(key));
        return { add, move, restyle, remove };
    }

    function sortEntries(list, key, descending) {
        const sorted = list.slice().sort((a, b) => String(a.item[key] || '').localeCompare(String(b.item[key] || ''), undefined, { numeric: true }));
        return descending ? sorted.reverse() : sorted;
    }

    // The administrator's colours and the start position, when set.
    function applyOptions(el) {
        const options = JSON.parse(el.getAttribute('data-map-options') || 'null') || {};
        Object.entries(options.colours || {}).forEach(([tone, colour]) => el.style.setProperty('--dmui-map-tone-' + tone, colour));
        return { layers: options.layers || KINDS, start: options.start || null };
    }

    function addBackground(map, el, win) {
        const doc = el.ownerDocument;
        const L = win.L;
        const kind = el.getAttribute('data-background-kind');
        const url = el.getAttribute('data-background-url');
        const note = el.querySelector('[data-map-no-background]');
        const gone = el.querySelector('[data-map-file-missing]');
        const missing = () => { note.hidden = false; };
        const credit = doc.createElement('span');
        credit.textContent = el.getAttribute('data-background-credit') || '';
        const options = { attribution: credit.innerHTML, maxZoom: 19 };
        if (kind === 'tiles') {
            const layer = L.tileLayer(url, options);
            let loaded = false;
            layer.on('tileload', () => { loaded = true; note.hidden = true; });
            layer.on('tileerror', () => { if (!loaded) missing(); });
            layer.addTo(map);
        } else if (kind === 'file' && win.protomapsL) {
            // Ask first: a missing file otherwise leaves a silent blank map.
            win.fetch(url, { headers: { Range: 'bytes=0-6' }, credentials: 'same-origin' }).then((response) => {
                if (!response.ok) { gone.hidden = false; return; }
                const dark = doc.documentElement.classList.contains('dark') || doc.documentElement.getAttribute('data-theme') === 'dark';
                win.protomapsL.leafletLayer(Object.assign({ url, flavor: dark ? 'dark' : 'light', lang: 'en' }, options)).addTo(map);
            }).catch(() => { gone.hidden = false; });
        } else missing();
    }

    function mountOne(el, win) {
        const doc = el.ownerDocument;
        const L = win.L;
        const find = (selector) => el.querySelector(selector);
        const rows = find('[data-map-rows]');
        const surface = find('[data-map-surface]');
        const toggle = find('[data-map-toggle]');
        const empty = find('[data-map-empty]');
        const failed = find('[data-map-failed]');
        const latInput = find('[data-map-lat]');
        const lngInput = find('[data-map-lng]');
        const useCentre = find('[data-map-use-centre]');
        const word = (name) => el.getAttribute('data-word-' + name) || '';
        const settings = applyOptions(el);
        let current = entries(JSON.parse(el.getAttribute('data-map-features') || '{}'));
        const layers = new Map();
        let drawn = new Map();
        let sort = null;
        let map = null;
        let chosen = null;
        let fitted = false;

        function tone(item) { return item.tone || 'neutral'; }

        function pinIcon(item) {
            return L.divIcon({ html: '', iconSize: [18, 18], className: 'dmui-map__pin dmui-map__pin--' + (item.shape || 'circle') + ' dmui-map__pin--' + tone(item) });
        }

        function popup(entry) {
            const box = doc.createElement('div');
            [entry.item.label, entry.item.state_label, entry.item.detail].filter(Boolean).forEach((text) => {
                const line = doc.createElement('div');
                line.textContent = text;
                box.appendChild(line);
            });
            return box;
        }

        function makeLayer(entry) {
            const item = entry.item;
            if (entry.kind === 'points') {
                if (!isPosition(item.lat, item.lng)) return null;
                return L.marker([item.lat, item.lng], { icon: pinIcon(item), keyboard: false, alt: item.label });
            }
            if (entry.kind === 'lines') {
                return L.polyline(item.parts || [], { weight: 4, className: 'dmui-map__shape dmui-map__shape--line dmui-map__shape--' + tone(item) });
            }
            return L.polygon(item.ring || [], { weight: 2, fillOpacity: 0.15, className: 'dmui-map__shape dmui-map__shape--' + tone(item) });
        }

        function add(entry) {
            if (!settings.layers.includes(entry.kind)) return;
            const layer = makeLayer(entry);
            if (!layer) return;
            layer.bindPopup(popup(entry)).addTo(map);
            layers.set(entry.key, layer);
        }

        function drop(key) {
            const layer = layers.get(key);
            if (layer) map.removeLayer(layer);
            layers.delete(key);
        }

        function draw() {
            if (!map) return;
            const diff = changes(drawn, current);
            diff.remove.forEach(drop);
            diff.add.forEach(add);
            diff.restyle.forEach((entry) => {
                drop(entry.key);
                add(entry);
            });
            diff.move.forEach((entry) => {
                const layer = layers.get(entry.key);
                if (!layer || (entry.kind === 'points' && !isPosition(entry.item.lat, entry.item.lng))) {
                    drop(entry.key);
                    add(entry);
                } else if (entry.kind === 'points') layer.setLatLng([entry.item.lat, entry.item.lng]);
                else layer.setLatLngs(entry.kind === 'lines' ? entry.item.parts : entry.item.ring);
            });
            current.forEach((entry) => {
                const layer = layers.get(entry.key);
                if (layer) layer.setPopupContent(popup(entry));
            });
            drawn = new Map(current.map((entry) => [entry.key, entry]));
        }

        function fit() {
            if (fitted) return;
            const all = [].concat(...current.map(latLngs));
            if (chosen) all.push(chosen.getLatLng());
            if (!all.length) return;
            map.fitBounds(all, { padding: [30, 30], maxZoom: 15, animate: false });
            fitted = true;
        }

        function placeChosen(move) {
            if (!latInput || !map) return;
            const lat = readNumber(latInput), lng = readNumber(lngInput);
            if (!isPosition(lat, lng)) {
                if (chosen) map.removeLayer(chosen);
                chosen = null;
                return;
            }
            if (!chosen) chosen = L.marker([lat, lng], { keyboard: false, icon: pinIcon({ shape: 'ring', tone: 'info' }) }).addTo(map);
            else chosen.setLatLng([lat, lng]);
            if (move) map.panTo([lat, lng], { animate: false });
        }

        function choose(latlng) {
            const wrapped = map.wrapLatLng(latlng);
            latInput.value = wrapped.lat.toFixed(6);
            lngInput.value = wrapped.lng.toFixed(6);
            placeChosen(false);
            latInput.dispatchEvent(new win.Event('change', { bubbles: true }));
        }

        function start() {
            if (map) { map.invalidateSize(); fit(); return; }
            map = L.map(find('.dmui-map-frame__canvas'), { worldCopyJump: true });
            map.attributionControl.setPrefix(false);
            if (settings.start) {
                map.setView([settings.start[0], settings.start[1]], settings.start[2]);
                // An administrator's start position is kept.
                fitted = true;
            } else map.setView([0, 0], 2);
            addBackground(map, el, win);
            draw();
            placeChosen(false);
            fit();
            if (latInput) {
                map.on('click', (event) => choose(event.latlng));
                useCentre.hidden = false;
                useCentre.addEventListener('click', () => choose(map.getCenter()));
                [latInput, lngInput].forEach((input) => input.addEventListener('input', () => placeChosen(true)));
            }
        }

        function show(on) {
            surface.hidden = !on;
            toggle.setAttribute('aria-expanded', String(on));
            toggle.textContent = word(on ? 'hide-map' : 'show-map');
            if (on) start();
        }

        function showOn(key) {
            if (!toggle.hidden) show(true);
            const entry = current.find((e) => e.key === key);
            const at = entry ? latLngs(entry) : [];
            if (!map || !at.length) return;
            if (at.length === 1) map.setView(at[0], Math.max(map.getZoom(), 15), { animate: false });
            else map.fitBounds(at, { padding: [30, 30], maxZoom: 15, animate: false });
            const layer = layers.get(key);
            if (layer) layer.openPopup();
            surface.scrollIntoView({ block: 'nearest' });
        }

        function rowFor(entry) {
            const row = doc.createElement('tr');
            row.setAttribute('data-map-key', entry.key);
            ['label', 'state', 'detail', 'position'].forEach((name) => {
                const cell = doc.createElement(name === 'label' ? 'th' : 'td');
                cell.setAttribute('data-map-cell', name);
                if (name === 'label') cell.setAttribute('scope', 'row');
                else cell.setAttribute('data-label', rows.getAttribute('data-label-' + name) || '');
                // State and detail take their text directly, so an empty cell is empty.
                if (name === 'label' || name === 'position') {
                    const holder = doc.createElement(name === 'label' && isLocalPath(entry.item.href) ? 'a' : 'span');
                    if (name === 'position') holder.setAttribute('data-map-position', '');
                    cell.appendChild(holder);
                }
                row.appendChild(cell);
            });
            return row;
        }

        // The position is a button that moves the map to the item.
        function showButton(row) {
            const cell = row.querySelector('[data-map-cell="position"]');
            let button = cell.querySelector('button');
            if (!button) {
                button = doc.createElement('button');
                button.type = 'button';
                button.className = 'dmui-map__show';
                button.appendChild(cell.querySelector('[data-map-position]'));
                cell.appendChild(button);
            }
            return button;
        }

        function setText(node, text) { if (node.textContent !== text) node.textContent = text; }

        function renderRows() {
            const have = new Map(Array.from(rows.children).map((row) => [row.getAttribute('data-map-key'), row]));
            const ordered = sort ? sortEntries(current, sort.key, sort.descending) : current;
            ordered.forEach((entry, index) => {
                const row = have.get(entry.key) || rowFor(entry);
                have.delete(entry.key);
                const head = row.querySelector('[data-map-cell="label"]').firstElementChild;
                setText(head, entry.item.label);
                if (head.tagName === 'A' && isLocalPath(entry.item.href)) head.setAttribute('href', entry.item.href);
                setText(row.querySelector('[data-map-cell="state"]'), entry.item.state_label || '');
                setText(row.querySelector('[data-map-cell="detail"]'), entry.item.detail || '');
                if (L) {
                    const button = showButton(row);
                    const text = positionText(entry, word('points'));
                    setText(button.querySelector('[data-map-position]'), text || word('show-on-map'));
                    button.setAttribute('aria-label', word('show-on-map') + ': ' + entry.item.label + (text ? ', ' + text : ''));
                    button.disabled = !latLngs(entry).length;
                } else setText(row.querySelector('[data-map-position]'), positionText(entry, word('points')));
                // Only move a row that is out of place, so focus stays where it is.
                if (rows.children[index] !== row) rows.insertBefore(row, rows.children[index] || null);
            });
            have.forEach((row) => row.remove());
            empty.hidden = current.length > 0;
        }

        el.querySelectorAll('[data-map-sort]').forEach((button) => button.addEventListener('click', () => {
            const key = button.getAttribute('data-map-sort');
            sort = { key, descending: !!sort && sort.key === key && !sort.descending };
            el.querySelectorAll('[data-map-sort]').forEach((other) => other.parentElement.removeAttribute('aria-sort'));
            button.parentElement.setAttribute('aria-sort', sort.descending ? 'descending' : 'ascending');
            renderRows();
        }));
        rows.addEventListener('click', (event) => {
            const button = event.target.closest('.dmui-map__show');
            if (button) showOn(button.closest('tr').getAttribute('data-map-key'));
        });
        renderRows();

        if (L) {
            const narrow = win.matchMedia('(max-width: 40rem)');
            const layout = () => {
                toggle.hidden = !narrow.matches;
                show(!narrow.matches);
            };
            toggle.addEventListener('click', () => show(surface.hidden));
            narrow.addEventListener('change', layout);
            layout();
        }

        const url = el.getAttribute('data-url');
        let busy = false;
        function refresh() {
            if (!url || busy || doc.hidden) return Promise.resolve();
            busy = true;
            return win.fetch(url, { headers: { Accept: 'application/json' }, credentials: 'same-origin', redirect: 'error' })
                .then((response) => (response.ok ? response.json() : Promise.reject(new Error(String(response.status)))))
                .then((features) => {
                    if (!features || !KINDS.every((kind) => Array.isArray(features[kind]))) throw new Error('shape');
                    current = entries(features);
                    renderRows();
                    draw();
                    if (map && !surface.hidden) fit();
                    failed.hidden = true;
                })
                .catch(() => { failed.hidden = false; })
                .finally(() => { busy = false; });
        }
        if (url) {
            const seconds = Math.max(5, Number(el.getAttribute('data-refresh-seconds')) || 30);
            win.setInterval(refresh, seconds * 1000);
            doc.addEventListener('visibilitychange', refresh);
        }
        return { refresh };
    }

    function mount(doc) {
        const win = doc.defaultView;
        return Array.from(doc.querySelectorAll('[data-dmui-map]')).map((el) => mountOne(el, win));
    }

    return { mount, changes, entries, latLngs, positionText, sortEntries, isPosition, isLocalPath, addBackground, applyOptions };
}));
