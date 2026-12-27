// static/heat.js: where photos were taken, as spots of color on the map.

const HEAT_CELL = 30;      // pixels: photos this close together are one spot
const HEAT_FAINTEST = 0.4; // so that a single photo can still be seen
const HEAT_REGROUP = 0.25; // zoom levels: how far to zoom before spots join or part
const HEAT_CROWD = 10;     // fewer photos than this in one place never get the last color

// The same longitude, on the side of the date line that is closer to `middle`.
function lngNear(lng, middle) {
    const turns = Math.round((middle - lng) / 360);
    return turns ? lng + 360 * turns : lng;
}

// The spots at a zoom level as [latitude, longitude, strength]. The place with
// the most photos of all is the measure for every other one, also when it is not
// on the screen. Going from 1 to 10 photos counts as much as from 10 to 100, or
// a home with thousands would leave nothing of a holiday with fifty.
function heatSpots(map, photos, zoom) {
    const cells = new Map(), middle = map.getCenter().lng;
    photos.forEach(({ lat, lng }) => {
        const { x, y } = map.project([lat, lngNear(lng, middle)], zoom);
        const key = `${Math.floor(x / HEAT_CELL)} ${Math.floor(y / HEAT_CELL)}`;
        const cell = cells.get(key) || { x: 0, y: 0, count: 0 };
        cells.set(key, { x: cell.x + x, y: cell.y + y, count: cell.count + 1 });
    });
    const most = [...cells.values()].reduce((so_far, cell) => Math.max(so_far, cell.count), HEAT_CROWD);
    return [...cells.values()].map(({ x, y, count }) => {
        const { lat, lng } = map.unproject([x / count, y / count], zoom);
        const share = Math.log(1 + count) / Math.log(1 + most);
        return [lat, lng, HEAT_FAINTEST + (1 - HEAT_FAINTEST) * share];
    });
}

function addHeat(map) {
    let photos = [];
    const layer = L.heatLayer([], {
        radius: 18,
        blur: 14,
        maxZoom: 0, // the strengths are for this zoom level already
        gradient: { 0.35: "#6a3df5", 0.6: "#c2359b", 0.8: "#f4703a", 1: "#ffc531" }
    }).addTo(map);
    // By itself the layer waits for the end of a move. Fingers zoom in many
    // small steps, and the spots go along with each of them.
    let grouped = map.getZoom(), middle = map.getCenter().lng, waiting = null;
    // So far that spots on the other side of the date line can come into view.
    function movedFar() {
        const bounds = map.getBounds(), half = (bounds.getEast() - bounds.getWest()) / 2;
        return Math.abs(map.getCenter().lng - middle) >= Math.max(10, 180 - half);
    }
    function follow() {
        waiting = null;
        if (map._animatingZoom) return; // the layer does that by itself
        if (Math.abs(map.getZoom() - grouped) >= HEAT_REGROUP || movedFar()) group();
        layer._reset();
    }
    function group() {
        [grouped, middle] = [map.getZoom(), map.getCenter().lng];
        layer.setLatLngs(heatSpots(map, photos, grouped));
    }
    map.on("move zoom", () => { waiting ??= requestAnimationFrame(follow); });
    map.on("zoomend", group);
    map.on("moveend", () => { if (movedFar()) group(); });
    return {
        show(next) {
            photos = next;
            group();
        }
    };
}
