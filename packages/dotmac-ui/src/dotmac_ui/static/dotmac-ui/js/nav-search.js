// Ranks workspace menu entries while the person types in the search box.
// The ranking is pure (no DOM, no globals); the box wiring is at the end.
// Every typed word must match a word of the label, group name or keywords;
// plural and singular forms match each other ("routes" finds "route").
function navigationStem(word) {
    if (word.length > 4 && word.endsWith('ies')) return word.slice(0, -3) + 'y';
    if (word.length > 4 && /(x|ch|sh|ss)es$/.test(word)) return word.slice(0, -2);
    if (word.length > 3 && word.endsWith('s') && !/(ss|us|is)$/.test(word)) return word.slice(0, -1);
    return word;
}

function navigationWords(text) {
    return String(text || '').toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
}

function navigationWordMatches(typed, word) {
    const a = navigationStem(typed);
    const b = navigationStem(word);
    return b.startsWith(a) || (b.length >= 4 && a.startsWith(b));
}

// entries: [{label, group, keywords: [], searchOnly}]. Returns the matches, best first:
// label (words match exactly, then as typed-ahead prefixes: label start before label
// anywhere), then keywords, then the group name. Shown pages beat search-only ones.
function rankNavigation(entries, query) {
    const typed = navigationWords(query);
    if (!typed.length) return [];
    const exact = (word, candidate) => navigationStem(word) === navigationStem(candidate);
    const covers = (words, same) => typed.every(word => words.some(candidate => same(word, candidate)));
    const starts = (words, same) => typed.length <= words.length && typed.every((word, i) => same(word, words[i]));
    const ranked = [];
    entries.forEach((entry, position) => {
        const label = navigationWords(entry.label);
        const keywords = (entry.keywords || []).flatMap(navigationWords);
        const group = navigationWords(entry.group);
        let tier;
        if (starts(label, exact)) tier = 0;
        else if (covers(label, exact)) tier = 1;
        else if (starts(label, navigationWordMatches)) tier = 2;
        else if (covers(label, navigationWordMatches)) tier = 3;
        else if (covers([...label, ...keywords], navigationWordMatches)) tier = 4;
        else if (covers([...label, ...keywords, ...group], navigationWordMatches)) tier = 5;
        else return;
        ranked.push({entry, tier, shown: entry.searchOnly ? 1 : 0, position});
    });
    ranked.sort((a, b) => a.tier - b.tier || a.shown - b.shown || a.position - b.position);
    return ranked.map(item => item.entry);
}

// The wiring. Entries are read from the menu itself ([data-nav-entry] with
// data-label and data-group); nothing is embedded in the page as script.
// Typing hides the workspace list and shows ranked matches; Escape clears;
// the arrow keys move between matches. Submitting still goes to the search
// page, so Enter on the box finds records.
function navigationEntries(doc) {
    return Array.from(doc.querySelectorAll('[data-nav-entry]')).map(link => ({
        label: link.getAttribute('data-label') || '',
        group: link.getAttribute('data-group') || '',
        keywords: [],
        href: link.getAttribute('href') || '',
    }));
}

function navigationRender(doc, list, matches) {
    list.textContent = '';
    // The row markup comes from the menu's own <template>, so its classes stay
    // in one place (the published component), not in this script.
    const proto = doc.querySelector('[data-nav-result-template]');
    if (!proto || !proto.content) return;
    matches.slice(0, 8).forEach(entry => {
        const item = proto.content.firstElementChild.cloneNode(true);
        const link = item.querySelector('[data-nav-result]');
        link.setAttribute('href', entry.href);
        const spans = link.querySelectorAll('span');
        spans[0].textContent = entry.label;
        spans[1].textContent = entry.group;
        list.appendChild(item);
    });
}

function navigationMount(doc) {
    const input = doc.querySelector('input[data-nav-search], [data-nav-search] input');
    const list = doc.querySelector('[data-nav-results]');
    const groups = doc.querySelector('[data-nav-groups]');
    if (!input || !list || !groups) return null;
    const entries = navigationEntries(doc);
    const reset = () => { input.value = ''; list.hidden = true; groups.hidden = false; list.textContent = ''; };
    const move = step => {
        const links = Array.from(list.querySelectorAll('[data-nav-result]'));
        if (!links.length) return;
        const at = links.indexOf(doc.activeElement);
        const next = at < 0 ? (step > 0 ? 0 : links.length - 1) : at + step;
        if (next < 0) input.focus(); else if (next < links.length) links[next].focus();
    };
    input.addEventListener('input', () => {
        const matches = rankNavigation(entries, input.value);
        if (!input.value.trim()) { reset(); return; }
        navigationRender(doc, list, matches);
        list.hidden = false;
        groups.hidden = true;
    });
    input.addEventListener('keydown', event => {
        if (event.key === 'Escape') { reset(); }
        else if (event.key === 'ArrowDown') { event.preventDefault(); move(1); }
    });
    list.addEventListener('keydown', event => {
        if (event.key === 'Escape') { reset(); input.focus(); }
        else if (event.key === 'ArrowDown') { event.preventDefault(); move(1); }
        else if (event.key === 'ArrowUp') { event.preventDefault(); move(-1); }
    });
    return {entries, reset};
}

if (typeof module === 'object' && module.exports) {
    module.exports = {rankNavigation, navigationStem, navigationEntries, navigationRender, navigationMount};
} else if (typeof document !== 'undefined') {
    document.addEventListener('DOMContentLoaded', () => navigationMount(document));
}
