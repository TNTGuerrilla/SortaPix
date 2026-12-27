// static/ground.js: the map under everything that has a place. It comes from
// OpenFreeMap, for the Map page and for the small map of one photo.
const MAP_SOURCES = '<a href="https://openfreemap.org" target="_blank" rel="noopener">OpenFreeMap</a> '
    + '<a href="https://www.openmaptiles.org/" target="_blank" rel="noopener">&copy; OpenMapTiles</a> '
    + 'Data from <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>';

function mapStyle() {
    const name = document.documentElement.classList.contains('dark') ? 'dark' : 'positron';
    return `https://tiles.openfreemap.org/styles/${name}`;
}

// MapLibre throws halfway through making a map if it cannot draw.
function canDraw() {
    if (!window.maplibregl) return false;
    const canvas = document.createElement('canvas');
    const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
    gl?.getExtension('WEBGL_lose_context')?.loseContext();
    return Boolean(gl);
}

// Keep the map in the theme of the page. `changes` is told before it does.
function followTheme(glMap, changes = () => {}) {
    let shown = mapStyle();
    new MutationObserver(() => {
        if (mapStyle() === shown) return;
        shown = mapStyle();
        changes();
        glMap.setStyle(shown);
    }).observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
}
