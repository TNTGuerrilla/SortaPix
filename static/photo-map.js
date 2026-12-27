// static/photo-map.js: the Map page. Where photos were taken is color on the map,
// and the photos of the part that is in view are in a list: a panel beside the
// map, or on a phone a sheet over it.
const MAP_CLOSEST = 17;   // zoom level: closer than this, a tap does not zoom
const MAP_FINGER = 30;    // pixels: how far from a tap the photos of a spot are
const MAP_LIST_PART = 60; // tiles to ask for at once
const MAP_LIST_MOST = 200; // and at most
const HEAT_KEY = "map-heat";

// The map under the photos comes from the internet. The heat does not wait for
// it, and stays when it is missing.
function drawGround(map) {
    const note = document.getElementById("map-note");
    const say = message => {
        note.textContent = message;
        note.hidden = !message;
    };
    if (!L.maplibreGL || !canDraw()) {
        say("This browser cannot draw the map, so only the places of your photos are shown.");
        return;
    }
    const ground = L.maplibreGL({
        style: mapStyle(),
        minZoom: -1, // Leaflet counts zoom levels from one higher
        attributionControl: { customAttribution: MAP_SOURCES }
    }).addTo(map);
    const glMap = ground.getMaplibreMap();

    // One missing piece is no reason for a message: only say something when
    // nothing at all came since the map was last moved.
    let arrived = false;
    const missing = () => {
        if (!arrived) say("The map could not be loaded, so only the places of your photos are shown.");
    };
    // A blocked connection can stay silent for minutes.
    const waiting = setTimeout(missing, 10000);
    glMap.on("error", missing);
    glMap.on("sourcedata", event => {
        if (event.tile?.state !== "loaded") return;
        arrived = true;
        clearTimeout(waiting);
        say("");
    });
    map.on("moveend", () => { arrived = false; });
    followTheme(glMap, () => { arrived = false; });
}

// "3 photos and 1 video"
function photosInWords(photos) {
    const videos = photos.filter(photo => photo.video).length, others = photos.length - videos;
    const some = (count, word) => `${count.toLocaleString()} ${word}${count === 1 ? "" : "s"}`;
    if (!photos.length) return "No photos here";
    return [others && some(others, "photo"), videos && some(videos, "video")].filter(Boolean).join(" and ");
}

// One day, or the months from the first to the last.
function datesInWords(photos) {
    const times = photos.map(photo => photo.modified).filter(Number.isFinite);
    if (!times.length) return "";
    const [first, last] = [times.reduce((a, b) => Math.min(a, b)), times.reduce((a, b) => Math.max(a, b))]
        .map(time => new Date(time * 1000));
    if (first.toDateString() === last.toDateString()) {
        return first.toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });
    }
    const [from, to] = [first, last].map(date => date.toLocaleDateString(undefined, { year: "numeric", month: "short" }));
    return from === to ? from : `${from} to ${to}`;
}

// The photos of an area, which come in parts as one scrolls.
function setUpAreaList(scroller, box, failed) {
    const end = scroller.querySelector(".area-end"), problem = document.getElementById("area-problem");
    let area = null, offset = 0, done = true, asking = null;

    async function more() {
        if (done || asking || !area) return;
        const asked = asking = new AbortController(), fresh = offset === 0;
        try {
            const query = new URLSearchParams({ ...area, offset, limit: MAP_LIST_PART });
            const res = await fetch(`/api/area?${query}`, { signal: asked.signal });
            if (!res.ok) throw new Error(res.statusText);
            const groups = await res.json();
            if (asked.signal.aborted) return;
            if (fresh) {
                box.replaceChildren();
                scroller.scrollTop = 0;
            }
            problem.hidden = true;
            appendGroups(box, groups);
            const count = groups.reduce((sum, group) => sum + group.tiles.length, 0);
            offset += count;
            done = count < MAP_LIST_PART;
        } catch (e) {
            if (asked.signal.aborted) return;
            console.error("The photos of this area could not be loaded:", e);
            asking = null;
            if (!fresh) return; // scrolling to the end asks again
            box.replaceChildren();
            problem.hidden = false;
            done = true;
            return failed();
        }
        asking = null;
        // Say it again, in case the end is still in view.
        watch.unobserve(end);
        watch.observe(end);
        viewerGoesOn();
    }

    const watch = new IntersectionObserver(seen => { if (seen.at(-1).isIntersecting) more(); }, { root: scroller, rootMargin: "400px" });
    watch.observe(end);
    window.addEventListener("tiles-changed", () => {
        // What is on its way was counted before the change.
        const onItsWay = Boolean(asking);
        asking?.abort();
        asking = null;
        if (offset) offset = box.querySelectorAll(".thumb[data-id]").length;
        if (onItsWay) more();
    });

    tileSource = {
        more,
        // The photos of this area again, see renew.js.
        async read(count) {
            if (!offset) return null;
            asking?.abort();
            const asked = asking = new AbortController(), groups = [];
            try {
                for (let have = 0, limit; have < count; have += limit) {
                    limit = Math.min(count - have, MAP_LIST_MOST);
                    const query = new URLSearchParams({ ...area, offset: have, limit });
                    const res = await fetch(`/api/area?${query}`, { signal: asked.signal });
                    if (!res.ok) throw new Error(res.statusText);
                    const more = await res.json();
                    groups.push(...more);
                    if (more.reduce((sum, group) => sum + group.tiles.length, 0) < limit) break;
                }
            } catch (e) {
                if (asked.signal.aborted) return null;
                throw e;
            } finally {
                if (asking === asked) asking = null;
            }
            return asked.signal.aborted ? null : groups;
        },
        shows(count) {
            offset = count;
            watch.unobserve(end);
            watch.observe(end);
        }
    };

    return {
        show(next) {
            asking?.abort();
            asking = null;
            [area, offset, done] = [next, 0, false];
            more();
        },
        // Whether the list has these photos, as far as it goes.
        fits(photos) {
            const tiles = [...box.querySelectorAll(".thumb[data-id]")].map(tileMedia);
            const ids = new Set(tiles.flatMap(top => [top, ...top.stack]).map(one => one.id));
            const time = new Map(photos.map(photo => [photo.id, photo.modified]));
            const last = done || !tiles.length ? -Infinity : time.get(tiles.at(-1).id);
            return [...ids].every(id => time.has(id)) && photos.every(photo => ids.has(photo.id) || photo.modified <= last && !done);
        }
    };
}

function setUpHeatSlider(box) {
    const slider = document.getElementById("heat");
    const show = () => {
        box.style.setProperty("--heat", slider.value / 100);
        slider.setAttribute("aria-valuetext", `${slider.value}%`);
    };
    const kept = localStorage.getItem(HEAT_KEY);
    if (kept) slider.value = kept;
    show();
    slider.addEventListener("input", () => {
        show();
        localStorage.setItem(HEAT_KEY, slider.value);
    });
    setUpMenu(document.getElementById("heat-btn"), document.getElementById("heat-menu"));
}

// To the page before this one. Things that are open here have steps of their own.
function leaveMap(event) {
    const from = document.referrer, steps = (history.state && history.state.open) || 0;
    // Otherwise the link goes to all photos.
    if (!from.startsWith(location.origin + "/") || new URL(from).pathname === "/login" || history.length < 2 + steps) return;
    event.preventDefault();
    history.go(-1 - steps);
}

document.addEventListener("DOMContentLoaded", async () => {
    const box = document.getElementById("map"), sheetBox = document.getElementById("map-list");
    const scroller = document.getElementById("area-scroll");
    setUpHeatSlider(box);
    document.getElementById("map-back").addEventListener("click", leaveMap);

    // The world is never smaller than the map is high, so nothing is empty.
    const fills = () => Math.log2(Math.max(box.clientHeight, 256) / 256), POLE = 85.0511;
    const map = L.map("map", {
        maxZoom: 20, minZoom: fills(), worldCopyJump: true, 
        maxBounds: [[-POLE, -1e5], [POLE, 1e5]], maxBoundsViscosity: 1
    }).setView([20, 0], 2);
    map.on("resize", () => map.setMinZoom(fills()));
    // Leaflet focuses the map as the mouse goes down, and must not scroll to it.
    box.focus = () => HTMLElement.prototype.focus.call(box, { preventScroll: true });
    drawGround(map);

    let photos = [], inView = [], area = null, shown = null, waiting = null, loaded = false, moved = false, loads = 0;
    map.on("dragstart zoomstart", () => { moved = true; });
    const list = setUpAreaList(scroller, document.getElementById("area-photos"), () => { shown = null; });
    const heat = addHeat(map);
    const sheet = setUpSheet(sheetBox, scroller, at => {
        // Pulling it up keeps its photos, also those of the part it covers now.
        // If the map moves because of it, the photos are asked for after that.
        if (at) fillIn(0);
        else look();
    });
    const listIsOpen = () => !isMobile() || sheet.stop() > 0;
    // The sheet covers half of the map at most: the whole sheet leaves nothing to see.
    const covered = () => !isMobile() ? 0
        : sheet.stop() ? map.getSize().y / 2 : sheetBox.querySelector(".map-list-head").offsetHeight;

    function fillIn(ms, first = () => {}) {
        clearTimeout(waiting);
        waiting = setTimeout(() => { first(); fill(); }, ms);
    }

    // What is in view now. The list follows when the map stands still.
    function look() {
        const { x, y } = map.getSize();
        const low = map.containerPointToLatLng([0, y - covered()]), high = map.containerPointToLatLng([x, 0]);
        area = { south: low.lat, west: low.lng, north: high.lat, east: high.lng };
        tell();
    }

    function tell() {
        if (!loaded) return;
        const middle = (area.west + area.east) / 2;
        inView = photos.filter(photo => {
            const lng = lngNear(photo.lng, middle);
            return photo.lat >= area.south && photo.lat <= area.north && lng >= area.west && lng <= area.east;
        });
        document.getElementById("area-count").textContent = photos.length ? photosInWords(inView) : "No photo has a location yet";
        document.getElementById("area-dates").textContent = datesInWords(inView);
    }

    function fill() {
        if (!loaded || !listIsOpen() || document.body.classList.contains("select-mode") || currentGallery.shown) return;
        const now = inView.map(photo => photo.id).join();
        if (now === shown) return;
        shown = now;
        list.show(area);
    }

    let looking = null;
    map.on("move zoom resize", () => {
        looking ??= requestAnimationFrame(() => {
            looking = null;
            look();
        });
    });
    map.on("movestart", () => clearTimeout(waiting));
    map.on("moveend resize", () => fillIn(200, look));
    // What was chosen would be lost with the list, so that waits, and an opened
    // photo comes from it.
    const later = new MutationObserver(fill);
    later.observe(document.body, { attributes: true, attributeFilter: ["class"] });
    later.observe(document.getElementById("media-modal"), { attributes: true, attributeFilter: ["style"] });

    // Go where these photos are, in the part of the map that the sheet leaves.
    function goTo(some, closest = MAP_CLOSEST, moves = true) {
        // Around the world the short way: it starts after the widest gap.
        const lngs = some.map(photo => photo.lng).sort((a, b) => a - b);
        let start = lngs[0], widest = start + 360 - lngs.at(-1);
        lngs.forEach((lng, i) => { if (i && lng - lngs[i - 1] > widest) [start, widest] = [lng, lng - lngs[i - 1]]; });
        const bounds = L.latLngBounds(some.map(({ lat, lng }) => [lat, lng < start ? lng + 360 : lng]));
        const room = L.point(0, covered());
        const zoom = Math.min(closest, map.getBoundsZoom(bounds, false, room.add([80, 80])));
        const middle = map.project(bounds.getCenter(), zoom).add(room.divideBy(2));
        map.setView(map.unproject(middle, zoom), zoom, { animate: moves });
    }

    map.on("click", event => {
        const near = photos.filter(({ lat, lng }) => map.latLngToContainerPoint([lat, lngNear(lng, event.latlng.lng)]).distanceTo(event.containerPoint) <= MAP_FINGER);
        if (!near.length) {
            if (isMobile()) sheet.rest(0);
            return;
        }
        if (isMobile() && !sheet.stop()) sheet.rest(1);
        goTo(near, Math.max(MAP_CLOSEST, map.getZoom()));
    });

    // Returns false if a newer request was made in the meantime.
    async function load() {
        const mine = ++loads, res = await fetch("/map_data");
        if (!res.ok) throw new Error(res.statusText);
        const all = await res.json();
        if (mine !== loads) return false;
        [photos, loaded] = [all, true];
        heat.show(photos);
        return true;
    }

    // The details of a photo lead here.
    window.showPlaceOf = id => {
        const asked = photos.find(photo => String(photo.id) === String(id));
        if (!asked) return false;
        if (isMobile()) sheet.rest(0);
        goTo([asked], 15, false);
        return true;
    };

    // Photos were hidden, deleted, or put back.
    window.addEventListener("tiles-changed", async () => {
        try {
            if (!await load()) return;
        } catch (e) {
            return console.error("Map error:", e);
        }
        tell();
        // The list did the same by itself, unless the map was moved since.
        shown = list.fits(inView) ? inView.map(photo => photo.id).join() : null;
        fill();
    });

    try {
        await load();
    } catch (e) {
        console.error("Map error:", e);
        document.getElementById("area-count").textContent = "The places could not be loaded";
        return;
    }
    if (!moved && !showPlaceOf(location.hash.slice(1)) && photos.length) goTo(photos, 15, false);
    look();
    fill();
});
