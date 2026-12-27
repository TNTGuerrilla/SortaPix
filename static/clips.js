// static/clips.js: videos in the gallery play a few seconds of themselves,
// without sound. With a mouse the one it is on, and on a phone those on the
// screen, one after another.
(function () {
    if (calm() || navigator.connection?.saveData) return;
    const REST_MS = 400, HOVER_MS = 200, LOOK_MS = 1000;
    const wait = ms => new Promise(done => setTimeout(done, ms));

    // The address of the clip of a video, or null when it has none.
    const clips = new Map();
    async function clipOf(id) {
        if (clips.has(id)) return clips.get(id);
        try {
            const answer = await fetch(`/video_clip?id=${id}`);
            clips.set(id, answer.ok ? URL.createObjectURL(await answer.blob()) : null);
        } catch {
            return null; // SortaPix does not answer now, and may later
        }
        return clips.get(id);
    }

    // Each start or stop is a new turn, which ends what belongs to the one before.
    let turn = 0;
    let shown = null;
    function stop() {
        shown?.remove();
        shown = null;
        return ++turn;
    }

    // Play the clip on this tile. Resolves once it has ended, to whether it played.
    async function play(tile, mine, loop) {
        const address = await clipOf(tile.dataset.id);
        if (mine !== turn || !address || !tile.isConnected) return false;
        const clip = document.createElement("video");
        Object.assign(clip, { className: "clip", muted: true, playsInline: true, loop, src: address });
        const ended = new Promise(done => ["ended", "error"].forEach(name => clip.addEventListener(name, done)));
        try {
            tile.querySelector("img").after(clip);
            shown = clip;
            await clip.play();
            await ended;
        } catch {
            return false; // stopped, or this device does not play videos by itself
        } finally {
            if (!loop) clip.remove();
        }
        return true;
    }

    function onScreen() {
        if (document.hidden || currentGallery.shown) return [];
        const room = document.querySelector(".content-area").getBoundingClientRect();
        return [...document.querySelectorAll('.gallery .thumb[data-video="true"]')].filter(tile => {
            const box = tile.getBoundingClientRect(), middle = box.top + box.height / 2;
            return box.height > 0 && middle > room.top && middle < room.bottom;
        });
    }

    async function takeTurns() {
        const mine = stop();
        await wait(REST_MS);
        let last = null;
        while (mine === turn) {
            const tiles = onScreen();
            last = tiles[(tiles.indexOf(last) + 1) % tiles.length] || null;
            if (!last || !(await play(last, mine, false))) await wait(LOOK_MS);
        }
    }

    if (window.matchMedia("(hover: none)").matches) {
        window.addEventListener("load", takeTurns);
        document.addEventListener("scroll", takeTurns, { capture: true, passive: true });
        return;
    }

    let under = null;
    document.addEventListener("mouseover", async event => {
        const tile = event.target.closest('.gallery .thumb[data-video="true"]');
        if (tile === under) return;
        under = tile;
        const mine = stop();
        if (!tile) return;
        await wait(HOVER_MS);
        if (mine === turn) play(tile, mine, true);
    });
})();
