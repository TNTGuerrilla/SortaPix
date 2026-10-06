// static/select.js: select several gallery tiles and stack them.
(function () {
    let active = false;
    let anchor = null;
    let bar = null;

    function tiles() {
        return Array.from(document.querySelectorAll('.gallery .thumb[data-path]'));
    }

    function selected() {
        return tiles().filter(t => t.classList.contains('selected'));
    }

    function ensureBar() {
        if (bar) return bar;
        bar = document.createElement('div');
        bar.className = 'select-bar hidden';
        const count = document.createElement('span');
        count.className = 'select-count';
        const stack = document.createElement('button');
        stack.className = 'select-stack';
        stack.textContent = 'Stack these';
        stack.onclick = stackSelected;
        const cancel = document.createElement('button');
        cancel.textContent = 'Cancel';
        cancel.onclick = () => setActive(false);
        bar.append(count, stack, cancel);
        document.body.appendChild(bar);
        return bar;
    }

    function update() {
        const b = ensureBar();
        const n = selected().length;
        b.querySelector('.select-count').textContent = `${n} selected`;
        b.querySelector('.select-stack').disabled = n < 2;
        b.classList.toggle('hidden', !active);
    }

    function setActive(on) {
        active = on;
        anchor = null;
        document.body.classList.toggle('select-mode', on);
        if (!on) tiles().forEach(t => t.classList.remove('selected'));
        const button = document.getElementById('select-btn');
        if (button) button.classList.toggle('active', on);
        update();
    }

    // Capture phase: a click on a tile in select mode never opens the viewer.
    document.addEventListener('click', e => {
        if (!active) return;
        const tile = e.target.closest('.gallery .thumb[data-path]');
        if (!tile) return;
        e.preventDefault();
        e.stopPropagation();
        const all = tiles();
        if (e.shiftKey && anchor && all.includes(anchor)) {
            const [from, to] = [all.indexOf(anchor), all.indexOf(tile)].sort((x, y) => x - y);
            all.slice(from, to + 1).forEach(t => t.classList.add('selected'));
        } else {
            tile.classList.toggle('selected');
            anchor = tile;
        }
        update();
    }, true);

    // Capture phase: read the modal's display state before modal.js's own
    // bubble-phase Escape handler (registered earlier) can close it, so a
    // single Escape does not both close the viewer and drop the selection.
    document.addEventListener('keydown', e => {
        if (!active || e.key !== 'Escape') return;
        const modal = document.getElementById('media-modal');
        if (modal && modal.style.display !== 'none' && modal.style.display !== '') return;
        setActive(false);
    }, true);

    async function stackSelected() {
        const paths = [];
        selected().forEach(t => {
            paths.push(t.dataset.path);
            try { JSON.parse(t.dataset.stack || '[]').forEach(p => paths.push(p)); } catch (err) { /* ignore */ }
        });
        const res = await fetch('/api/stacks', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ paths: [...new Set(paths)] })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) { customAlert('Error: ' + (data.error || res.statusText)); return; }
        window.location.reload();
    }

    window.toggleSelectMode = () => setActive(!active);

    document.addEventListener('DOMContentLoaded', () => {
        const button = document.getElementById('select-btn');
        if (!button) return;
        if (tiles().length) button.hidden = false;
        // Tiles can also arrive later from a lazy loader, which may add the
        // first .gallery itself. Watch the whole container so the button
        // unhides as soon as any tile appears in any group.
        const container = document.querySelector('.gallery-container') || document.querySelector('.gallery');
        if (!container) return;
        const observer = new MutationObserver(() => {
            if (tiles().length) {
                button.hidden = false;
                observer.disconnect();
            }
        });
        observer.observe(container, { childList: true, subtree: true });
    });
})();
