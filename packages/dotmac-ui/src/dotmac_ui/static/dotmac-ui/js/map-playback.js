// The map behind `map_playback`. Needs map-view.js (background and colours).
// Without it the trips, stops and gaps are still listed.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacMapPlayback = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root.document));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const PLAY_SECONDS = 60; // a whole day plays in about this long
    const TICK = 100;

    // Where the thing was at `time`: nowhere inside a gap. Positions are
    // [at, lat, lng] or [at, lat, lng, until].
    function at(positions, parts, time) {
        let low = 0, high = positions.length - 1;
        while (low < high) {
            const middle = (low + high + 1) >> 1;
            if (positions[middle][0] <= time) low = middle;
            else high = middle - 1;
        }
        const here = positions[low];
        const until = here[3] || here[0];
        if (time <= until || low === positions.length - 1) return { index: low, position: [here[1], here[2]] };
        // Between two fixes: unknown when the line is broken there.
        if (parts.some((part) => part[1] === low)) return { index: low, position: null };
        const next = positions[low + 1];
        const share = (time - until) / (next[0] - until);
        return { index: low, position: [here[1] + (next[1] - here[1]) * share, here[2] + (next[2] - here[2]) * share] };
    }

    function lines(positions, parts) {
        return parts.map((part) => positions.slice(part[0], part[1] + 1).map((p) => [p[1], p[2]]));
    }

    function mountOne(el, win) {
        const raw = el.getAttribute('data-track');
        if (!raw || !win.L || !win.DotmacMapView) return null;
        const track = JSON.parse(raw);
        const positions = track.positions;
        if (!positions.length) return null;
        const L = win.L;
        const doc = el.ownerDocument;
        const find = (selector) => el.querySelector(selector);
        const surface = find('[data-map-surface]');
        const slider = find('[data-playback-slider]');
        const toggle = find('[data-playback-toggle]');
        const now = find('[data-playback-now]');
        const first = positions[0][0];
        const lastFix = positions[positions.length - 1];
        const last = lastFix[3] || lastFix[0];
        const clock = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23', timeZone: el.getAttribute('data-time-zone') || 'UTC' });
        win.DotmacMapView.applyOptions(el);
        surface.hidden = false;
        const map = L.map(find('.dmui-map-frame__canvas'), { worldCopyJump: true });
        map.attributionControl.setPrefix(false);
        const bounds = L.latLngBounds(positions.map((p) => [p[1], p[2]]));
        map.fitBounds(bounds, { padding: [30, 30], maxZoom: 16, animate: false });
        win.DotmacMapView.addBackground(map, el, win);
        // One line per part, so a gap stays empty.
        lines(positions, track.parts).forEach((line) => {
            L.polyline(line, { weight: 4, interactive: false, className: 'dmui-map__shape dmui-map__shape--line dmui-map__shape--info' }).addTo(map);
        });
        const icon = (shape, tone) => L.divIcon({ html: '', iconSize: [18, 18], className: 'dmui-map__pin dmui-map__pin--' + shape + ' dmui-map__pin--' + tone });
        track.stops.forEach((stop) => {
            const text = doc.createElement('div');
            text.textContent = stop.from + ' - ' + stop.to;
            L.marker([stop.lat, stop.lng], { icon: icon('square', 'warning'), keyboard: false }).bindPopup(text).addTo(map);
        });
        const marker = L.marker([positions[0][1], positions[0][2]], { icon: icon('circle', 'positive'), keyboard: false, zIndexOffset: 1000 }).addTo(map);
        slider.min = String(first);
        slider.max = String(last);
        slider.value = String(first);
        let timer = null;

        function show(time) {
            const where = at(positions, track.parts, time);
            const stopped = track.stops.some((stop) => time >= stop.since && time <= stop.until);
            const state = el.getAttribute('data-word-' + (!where.position ? 'no-data' : stopped ? 'stopped' : 'moving'));
            const text = clock.format(new Date(time * 1000)) + ' ' + state;
            now.textContent = text;
            slider.setAttribute('aria-valuetext', text);
            if (!where.position) marker.remove();
            else {
                marker.setLatLng(where.position);
                if (!map.hasLayer(marker)) marker.addTo(map);
            }
        }

        function stop() {
            if (timer !== null) win.clearInterval(timer);
            timer = null;
            toggle.textContent = toggle.getAttribute('data-word-play');
        }

        function play() {
            if (Number(slider.value) >= last) slider.value = String(first);
            const step = Math.max(1, Math.round((last - first) / (PLAY_SECONDS * 1000 / TICK)));
            toggle.textContent = toggle.getAttribute('data-word-pause');
            timer = win.setInterval(() => {
                const next = Math.min(last, Number(slider.value) + step);
                slider.value = String(next);
                show(next);
                if (next >= last) stop();
            }, TICK);
        }

        toggle.addEventListener('click', () => (timer === null ? play() : stop()));
        slider.addEventListener('input', () => { stop(); show(Number(slider.value)); });
        el.querySelectorAll('[data-playback-at]').forEach((button) => button.addEventListener('click', () => {
            const index = Number(button.getAttribute('data-playback-at'));
            const fix = positions[index];
            // A gap starts just after its last fix.
            const time = button.getAttribute('data-playback-kind') === 'stops' ? fix[0] : (fix[3] || fix[0]) + (button.getAttribute('data-playback-kind') === 'gaps' ? 1 : 0);
            stop();
            slider.value = String(time);
            show(time);
            map.panTo([fix[1], fix[2]], { animate: false });
            surface.scrollIntoView({ block: 'nearest' });
        }));
        show(first);
        return { show };
    }

    function mount(doc) {
        const win = doc.defaultView;
        return Array.from(doc.querySelectorAll('[data-dmui-playback]')).map((el) => mountOne(el, win));
    }

    return { mount, at, lines };
}));
