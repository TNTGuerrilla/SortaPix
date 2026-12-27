// static/renew.js: bring the photos on this page up to date without loading the
// page again, so that one stays where one was.

// Pages that load more photos as one scrolls say here how to ask for them:
// `read(count)` gives the groups of that many tiles from the start, or null if
// they are no longer wanted, `shows(count)` is told how many are there now, and
// `more()` adds the next ones to the page.
let tileSource = null;

// Other pages come with all of their photos.
async function readWholePage() {
    const res = await fetch(location.href);
    if (!res.ok) throw new Error(res.statusText);
    const page = new DOMParser().parseFromString(await res.text(), "text/html");
    return [...page.querySelectorAll(".gallery-container .date-group")].map(group => ({
        date: group.querySelector(".date-label").textContent.trim(),
        tiles: [...group.querySelectorAll(".thumb[data-id]")].map(tile => (
            { ...tileMedia(tile), options: JSON.parse(tile.dataset.options || "{}") }))
    }));
}

let tileChanges = 0, renewals = 0;
window.addEventListener("tiles-changed", () => { tileChanges++; });

const tilesOn = box => [...box.querySelectorAll(".thumb[data-id]")];

async function renewTiles() {
    const box = document.querySelector(".gallery-container");
    if (!box) return;
    const mine = ++renewals;
    let groups, seen;
    try {
        do {
            seen = tileChanges; // what is hidden meanwhile would come back
            // Enough for every photo that is folded into a stack now.
            const count = tilesOn(box).reduce((sum, tile) => sum + 1 + tileMedia(tile).stack.length, 0);
            groups = await (tileSource ? tileSource.read(Math.max(count, 50)) : readWholePage());
        } while (seen !== tileChanges);
    } catch (e) {
        console.error("The photos could not be brought up to date:", e);
        return showToast("This page could not be brought up to date. Load it again to see the change.");
    }
    if (!groups || mine !== renewals) return;
    closeDropdowns();
    keepPlace(box, () => putTiles(box, groups));
    tileSource?.shows(tilesOn(box).length);
    viewerFollows();
}

// Tiles that stay the same are used again, so their pictures do not load twice.
function putTiles(box, groups) {
    const same = media => JSON.stringify([media.id, media.name, media.video, media.stack.map(one => [one.id, one.name])]);
    const kept = new Map();
    tilesOn(box).forEach(tile => {
        const key = same(tileMedia(tile));
        kept.set(key, [...(kept.get(key) || []), tile]);
    });
    box.querySelectorAll(".date-group").forEach(group => group.remove());
    appendGroups(box, groups, tileSource?.optionsOf, media => kept.get(same(media))?.shift());
}

// Change the tiles, and scroll so that the first one in view stays where it is.
function keepPlace(box, change) {
    let scroller = box;
    while (scroller && !(/auto|scroll/.test(getComputedStyle(scroller).overflowY) && scroller.scrollHeight > scroller.clientHeight)) {
        scroller = scroller.parentElement;
    }
    if (!scroller?.scrollTop) return change();
    const { top, bottom } = scroller.getBoundingClientRect();
    const inView = tilesOn(box).map(tile => ({ tile, id: tileId(tile), at: tile.getBoundingClientRect() }))
        .filter(({ at }) => at.height && at.bottom > top && at.top < bottom);
    const scrolled = scroller.scrollTop;
    change();
    // Widths of rows are set right after the tiles changed, see theme.js.
    queueMicrotask(() => {
        const stays = inView.find(({ tile }) => tile.isConnected);
        const first = stays || inView[0];
        const now = stays?.tile || first && tilesOn(box).find(tile => tileMedia(tile).stack.some(one => one.id === first.id) || tileId(tile) === first.id);
        scroller.scrollTop = scrolled;
        if (now) scroller.scrollTop += now.getBoundingClientRect().top - first.at.top;
    });
}
