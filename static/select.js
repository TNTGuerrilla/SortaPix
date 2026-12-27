// static/select.js: select several gallery tiles and stack them.
(function () {
    let active = false;
    let anchor = null;
    let bar = null;
    let forget = () => {};

    function tiles() {
        return Array.from(document.querySelectorAll('.gallery .thumb[data-id]'));
    }

    function selected() {
        return tiles().filter(t => t.classList.contains('selected'));
    }

    function actionButton(label, action) {
        const button = document.createElement('button');
        button.className = 'select-action';
        button.textContent = label;
        button.onclick = () => { const chosen = selected(); setActive(false); action(chosen); };
        return button;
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
        const hide = actionButton('Hide', chosen => hideTiles(chosen));
        const others = [];
        if (SIGNED_IN) others.push(actionButton('Hide for everyone', chosen => hideTiles(chosen, true)));
        if (CAN_DELETE) others.push(actionButton('Delete files', deleteTiles));
        const cancel = document.createElement('button');
        cancel.textContent = 'Cancel';
        cancel.onclick = () => setActive(false);
        bar.append(count, stack, hide, ...others, cancel);
        document.body.appendChild(bar);
        return bar;
    }

    function update() {
        const b = ensureBar();
        const n = selected().length;
        b.querySelector('.select-count').textContent = `${n} selected`;
        b.querySelector('.select-stack').disabled = n < 2;
        b.querySelectorAll('.select-action').forEach(button => { button.disabled = n < 1; });
        b.classList.toggle('hidden', !active);
    }

    function setActive(on) {
        forget();
        forget = on ? backCloses(() => setActive(false)) : () => {};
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
        const tile = e.target.closest('.gallery .thumb[data-id]');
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
        if (selected().length) update();
        else setActive(false);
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
        const ids = selected().map(tileMedia).flatMap(media => [media.id, ...media.stack.map(m => m.id)]);
        const res = await fetch('/api/stacks', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ids: [...new Set(ids)] })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) { customAlert('Error: ' + (data.error || res.statusText)); return; }
        window.location.reload();
    }

    window.toggleSelectMode = () => setActive(!active);

    // Start selecting with this tile, or add it to what is selected.
    window.selectFrom = tile => {
        if (!active) setActive(true);
        tile.classList.add('selected');
        anchor = tile;
        update();
    };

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
