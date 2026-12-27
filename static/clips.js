// static/clips.js: videos in the gallery play a few seconds of themselves,
// without sound. With a mouse the one it is on, and on a phone those on the
// screen, one after another.
let restClips = () => {}; // when a photo or video is opened
(function () {
    if (calm() || navigator.connection?.saveData) return;
    const REST_MS = 400, HOVER_MS = 200, LOOK_MS = 1000, LONGEST_MS = 6000, KEPT = 20;
    const wait = ms => new Promise(done => setTimeout(done, ms));

    // Only one is asked for at a time: a browser allows a few requests, and the
    // photo that someone opens needs them.
    let asking = null;
    const clips = new Map(); // the last ones: the address by number, null for none
    async function clipOf(id) {
        if (clips.has(id)) return clips.get(id);
        const request = asking = new AbortController();
        try {
            const answer = await fetch(`/video_clip?id=${id}`, { signal: request.signal });
            if (!answer.ok && answer.status !== 404) return null; // it may be there later
            clips.set(id, answer.ok ? URL.createObjectURL(await answer.blob()) : null);
        } catch {
            return null;
        }
        if (clips.size > KEPT) {
            const [oldest, address] = clips.entries().next().value;
            clips.delete(oldest);
            if (address) URL.revokeObjectURL(address);
        }
        return clips.get(id);
    }

    const clip = document.createElement("video");
    Object.assign(clip, { className: "clip", muted: true, playsInline: true });
    restClips = () => {
        asking?.abort();
        clip.remove(); // which pauses it
    };

    // Each start or stop is a new turn, which ends what belongs to the one before.
    let turn = 0;
    function stop() {
        restClips();
        return ++turn;
    }

    // Play the clip on this tile. Resolves once it has ended or was taken away,
    // to whether it played.
    async function play(tile, mine, loop) {
        const address = await clipOf(tile.dataset.id);
        if (mine !== turn || !address || !tile.isConnected || currentGallery.shown) return false;
        Object.assign(clip, { loop, src: address });
        tile.querySelector("img").after(clip);
        try {
            await clip.play();
            const over = new Promise(done => {
                clip.onended = clip.onerror = done;
                clip.onpause = () => { if (!clip.ended) done(); }; // taken away
            });
            await (loop ? over : Promise.race([over, wait(LONGEST_MS)]));
        } catch {
            return false; // taken away, or this device does not play videos by itself
        } finally {
            if (mine === turn) clip.remove();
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
