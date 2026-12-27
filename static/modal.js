// static/modal.js

let currentCropper = null;
let currentGallery = {
    tiles: [],
    elements: [],   // the tiles on the page that `tiles` stands for
    shown: null,
    currentIndex: -1,
    options: {},
    photo: null,    // the full photo, which may still be loading
    unavailable: false, // its file cannot be opened now
    drawMap: () => {},  // draws the map in its details, which waits until they are open
    leaving: null   // ends the requests for what is shown
};
// How long the full photo may take before the viewer says that it is loading.
const PATIENCE_MS = 4000;
// How close to the last photo on the page the viewer asks for more of them.
const READ_AHEAD = 10;

// What a gallery tile stands for: one photo or video, and the others folded
// into its stack.
function tileMedia(tile) {
    let stack = [];
    try { stack = JSON.parse(tile.dataset.stack || "[]"); } catch (e) { /* a tile without a stack */ }
    return { id: Number(tile.dataset.id), name: tile.dataset.name, video: tile.dataset.video === "true", stack };
}

let forgetViewer = () => {};

function readTiles() {
    currentGallery.elements = Array.from(document.querySelectorAll('.thumb[data-id]'));
    currentGallery.tiles = currentGallery.elements.map(tileMedia);
}

function showModal(id, isVideo, options = {}) {
    // Rebuilt on every open so lazily loaded tiles are included.
    readTiles();
    restClips();
    currentGallery.currentIndex = currentGallery.tiles.findIndex(t => t.id === id);
    currentGallery.options = options;
    forgetViewer();
    forgetViewer = backCloses(closeModal);
    // The map and other pages without tiles open a photo by its number alone.
    renderModalContent(currentGallery.tiles[currentGallery.currentIndex] || { id, name: "", video: isVideo }, options);
    if (!isMobile() && localStorage.getItem(INFO_KEY) === "open") toggleDetails(true);
}

// Which tile has this photo, itself or in its stack: the nearest one to
// `near`, since a page can show a photo more than once. Or -1.
function findTile(id, near) {
    const distance = i => Math.abs(i - near);
    return currentGallery.tiles.reduce((best, tile, i) =>
        [tile, ...tile.stack].some(media => media.id === id) && (best < 0 || distance(i) < distance(best)) ? i : best, -1);
}

// The tiles of the page changed: find the open photo among them again.
function refreshTiles() {
    const { shown, currentIndex } = currentGallery;
    readTiles();
    const at = findTile(shown.id, currentIndex);
    currentGallery.currentIndex = at < 0 ? Math.min(currentIndex, currentGallery.tiles.length - 1) : at;
}

// The tiles were stacked, unstacked or renamed. The photo that is open stays.
function viewerFollows() {
    const { shown } = currentGallery;
    if (!shown) return;
    refreshTiles();
    const tile = currentGallery.tiles[currentGallery.currentIndex];
    shown.name = [tile, ...(tile?.stack || [])].find(media => media?.id === shown.id)?.name ?? shown.name;
    renderStackStrip(document.getElementById("media-view"), shown);
    showArrows();
    readAhead();
}

// Without a next or previous photo an arrow keeps its room, so the other stays
// at its side.
function showArrows() {
    document.querySelectorAll("#media-view .nav-btn").forEach((button, i) => {
        button.style.visibility = currentGallery.tiles[currentGallery.currentIndex + (i ? 1 : -1)] ? "" : "hidden";
    });
}

// The page loads more photos as one scrolls, which nobody does while one is open.
function readAhead() {
    const { shown, tiles, currentIndex } = currentGallery;
    if (shown && currentIndex >= 0 && tiles.length - currentIndex <= READ_AHEAD) tileSource?.more();
}

// The page has loaded more photos.
function viewerGoesOn() {
    if (!currentGallery.shown) return;
    refreshTiles();
    showArrows();
    readAhead();
}

// These photos left the page. If one of them is open, go to the next one.
// Returns that move, for when the photos come back.
function viewerMovesOn(ids) {
    const { shown, currentIndex } = currentGallery;
    if (!shown) return null;
    refreshTiles();
    if (!ids.includes(shown.id)) return null;
    const stays = currentGallery.tiles.map((tile, i) => ids.includes(tile.id) ? -1 : i).filter(i => i >= 0);
    const next = stays.find(i => i >= currentIndex) ?? stays.at(-1);
    if (next === undefined) {
        closeModal();
        return null;
    }
    currentGallery.currentIndex = next;
    renderModalContent(currentGallery.tiles[next], currentGallery.options);
    return { photo: shown, at: currentIndex, to: currentGallery.shown.id };
}

// The photos are back. Show the one that was open, unless someone has gone on
// to another photo since.
function viewerGoesBack(move) {
    if (!currentGallery.shown) return;
    refreshTiles();
    if (!move || currentGallery.shown.id !== move.to) return;
    const at = findTile(move.photo.id, move.at);
    currentGallery.currentIndex = at < 0 ? Math.min(move.at, currentGallery.tiles.length - 1) : at;
    renderModalContent(move.photo, currentGallery.options);
}

// The details are a panel beside the photo. On a phone they are a tray that
// comes up over its lower part, and its size is up to gestures.js.
const infoIsOpen = () => document.getElementById("media-modal").classList.contains("with-details");
let forgetDetails = () => {};
function toggleDetails(open = !infoIsOpen()) {
    const changes = open !== infoIsOpen();
    document.getElementById("media-modal").classList.toggle("with-details", open);
    document.getElementById("viewer-details").setAttribute("aria-expanded", String(open));
    forgetDetails();
    forgetDetails = open && isMobile() ? backCloses(() => toggleDetails(false)) : () => {};
    trayMoves(open);
    // Once the tray has arrived, as drawing a map takes a moment.
    if (open && changes) setTimeout(() => { if (infoIsOpen()) currentGallery.drawMap(); }, isMobile() ? 250 : 0);
}

// Someone at a computer who opened the panel wants it for the next photo too.
const INFO_KEY = "viewer-info";
function chooseDetails() {
    toggleDetails();
    if (!isMobile()) localStorage.setItem(INFO_KEY, infoIsOpen() ? "open" : "closed");
}

const openTile = () => currentGallery.elements[currentGallery.currentIndex] || null;

function toggleViewerMenu(button) {
    const menu = document.getElementById("viewer-menu"), { shown, options, unavailable } = currentGallery;
    fillMenu(menu, shown, openTile());
    const more = [["Download", () => { window.location.href = `/download/${shown.id}`; }]];
    if (!shown.video && options.person) more.push(["Set as profile picture", () => openCropModal(shown.id, "person", options.person)]);
    if (!shown.video && options.album) more.push(["Set as album cover", () => openCropModal(shown.id, "album", options.album)]);
    if (!unavailable) menu.prepend(...more.map(([label, action]) => {
        const item = makeElement("button", "", label);
        item.onclick = action;
        return item;
    }));
    toggleDropdown(button);
}

// `ready` is a preview of it that is on the screen already, after a swipe.
function renderModalContent(media, options, ready = null) {
    // The photo on screen: a stack member picked in the strip, not always
    // the tile at currentIndex.
    Object.assign(currentGallery, { shown: media, unavailable: false, drawMap: () => {} });
    document.getElementById("viewer-zoom").hidden = media.video;
    const modal = document.getElementById("media-modal");
    const mediaContainer = document.getElementById("media-view");
    const sidebarContainer = document.getElementById("sidebar-content");
    
    if (!modal || !mediaContainer || !sidebarContainer) {
        console.error("Modal elements not found!", { modal, mediaContainer, sidebarContainer });
        return;
    }

    clearView(mediaContainer);
    closeDropdowns(); // the menu is about the photo that was shown
    const leaving = currentGallery.leaving = new AbortController();
    sidebarContainer.innerHTML = "<p style='color: var(--text-secondary);'>Loading details...</p>";

    const navOverlay = makeElement("div", "nav-overlay");
    [[-1, "Previous", "arrow_back_ios"], [1, "Next", "arrow_forward_ios"]].forEach(([step, label, icon]) => {
        const button = makeElement("button", "nav-btn", materialIcon(icon, "24px"));
        button.type = "button";
        button.setAttribute("aria-label", label);
        button.onclick = () => goToTile(currentGallery.currentIndex + step);
        navOverlay.append(button);
    });

    // The photo and what is drawn on it, which move and grow together.
    const stage = document.createElement("div");
    stage.className = "media-stage";
    mediaContainer.append(stage, navOverlay);
    showArrows();
    readAhead();

    // 1. Load Media
    try {
        const preview = showPreview(stage, media, ready);
        if (media.video) {
            const video = document.createElement("video");
            video.controls = true;
            video.autoplay = true;
            video.playsInline = true;

            const source = document.createElement("source");
            // No type: the server names it, and a browser skips a source whose
            // type it does not know, even when it could play the video.
            source.src = `/media_proxy?id=${media.id}`;
            
            video.appendChild(source);
            stage.appendChild(video);
            video.addEventListener("loadeddata", () => preview.remove(), { signal: leaving.signal });
            sayWhenSlow(leaving.signal, [[video, "loadedmetadata"], [source, "error"]]);
        } else {
            // The preview is on this computer. The photo may be on one that is
            // slow, or does not answer.
            const img = currentGallery.photo = document.createElement("img");
            img.alt = "media";
            img.decoding = "sync";  // no gap between the preview and the photo
            img.addEventListener("load", () => {
                preview.remove();
                stage.appendChild(img);
            }, { signal: leaving.signal });
            sayWhenSlow(leaving.signal, [[img, "load"], [img, "error"]]);
            img.addEventListener("error", () => showNote("The full photo could not be opened."), { signal: leaving.signal });
            img.src = `/media_proxy?id=${media.id}`;
        }
        renderStackStrip(mediaContainer, media);

        modal.style.display = "flex";
        document.body.style.overflow = "hidden";
        
        // 2. Fetch & Render Metadata (Sidebar)
        fetchMetadata(media, sidebarContainer, options);

    } catch (e) {
        console.error("Error building modal content:", e);
        customAlert("Failed to display media.", "Error");
    }
}

// Empty the viewer, and end what still loads for it. A browser allows only a
// few requests at a time, so those for a drive that does not answer would hold
// up the next photo.
function clearView(container) {
    stopGestures();
    stopLoading(container);
    container.innerHTML = "";
}

function stopLoading(container) {
    stopMarking();
    if (currentGallery.leaving) currentGallery.leaving.abort();
    const photo = currentGallery.photo;
    if (photo) {
        photo.removeAttribute("src");
        photo.remove();
    }
    currentGallery.leaving = currentGallery.photo = null;
    const video = container.querySelector("video");
    if (video) {
        video.pause();
        video.replaceChildren();
        video.load();
        video.remove();
    }
}

function showPreview(container, media, ready = null) {
    const preview = ready || document.createElement("img");
    if (!ready) {
        preview.className = "media-preview";
        preview.alt = "";
        preview.onerror = () => preview.remove();
        preview.src = previewUrl(media);
    }
    container.appendChild(preview);
    return preview;
}

// A text at the bottom of the viewer, in place of the one before.
function showNote(text) {
    const view = document.getElementById("media-view");
    view.querySelectorAll(":scope > .media-note").forEach(note => note.remove());
    if (!text) return;
    const note = document.createElement("p");
    note.className = "media-note";
    note.textContent = text;
    view.appendChild(note);
}

function sayWhenSlow(signal, endings) {
    const timer = setTimeout(() => showNote("Still loading the original."), PATIENCE_MS);
    signal.addEventListener("abort", () => clearTimeout(timer));
    endings.forEach(([element, event]) => element.addEventListener(event, () => {
        clearTimeout(timer);
        showNote("");
    }, { signal }));
}

function goToTile(index, ready = null) {
    if (!currentGallery.tiles[index]) return readAhead(); // in case that failed before
    currentGallery.currentIndex = index;
    renderModalContent(currentGallery.tiles[index], currentGallery.options, ready);
}

// The file cannot be opened now, so show its preview and say why.
function showUnavailable(media, text) {
    const view = document.getElementById("media-view");
    if (!currentGallery.shown || currentGallery.shown.id !== media.id) return;
    // The rest stays: a finger may be moving it.
    stopLoading(view);
    // Changing a tag asks for the details again.
    currentGallery.leaving = new AbortController();
    const stage = view.querySelector(".media-stage:not(.beside)");
    stage.querySelectorAll(".face-box").forEach(box => box.remove());
    if (!stage.querySelector(".media-preview")) showPreview(stage, media);
    showNote(text);
}

function enableManualSelection(media, mode = "face") {
    const img = currentGallery.photo;
    if (!img) return;
    if (!img.isConnected) {
        customAlert("The full photo is still loading. Try again in a moment.");
        return;
    }

    if (isMobile()) toggleDetails(false); // the whole photo, to mark something in it
    showWhole();

    stopMarking();
    const forget = backCloses(() => stopMarking());
    stopMarking = () => {
        stopMarking = () => {};
        forget();
        cropper.destroy();
        currentCropper = null;
        document.getElementById("selection-controls")?.remove();
    };

    const cropper = currentCropper = new Cropper(img, {
        viewMode: 1,
        dragMode: 'crop',
        autoCrop: true,
        autoCropArea: 0.2, // Start small
        movable: false,
        zoomable: false,
        rotatable: false,
        scalable: false,
        ready() {
            // Add Confirm/Cancel buttons overlaid on the view
            if (currentCropper === cropper) showSelectionControls(media, mode);
        }
    });
}

// Take away the box that is being drawn on the photo, and its buttons.
let stopMarking = () => {};

function showSelectionControls(media, mode = "face") {
    const container = document.getElementById("media-view");
    
    const controls = document.createElement("div");
    controls.id = "selection-controls";
    controls.style.position = "absolute";
    controls.style.bottom = "20px";
    controls.style.left = "50%";
    controls.style.width = "max-content";
    controls.style.transform = "translateX(-50%)";
    controls.style.zIndex = "2000";
    controls.style.display = "flex";
    controls.style.gap = "12px";

    controls.innerHTML = `
        <button id="sel-cancel" class="nav-btn" style="background: #ef4444; width:auto; padding: 8px 16px; border-radius: 4px; font-size: 14px;">Cancel</button>
        <button id="sel-confirm" class="nav-btn" style="background: #22c55e; width:auto; padding: 8px 16px; border-radius: 4px; font-size: 14px;">${mode === "object" ? "Confirm Object" : "Confirm Face"}</button>
    `;

    container.appendChild(controls);

    document.getElementById("sel-cancel").onclick = (e) => {
        e.stopPropagation();
        stopMarking();
    };

    document.getElementById("sel-confirm").onclick = async (e) => {
        e.stopPropagation();
        const data = currentCropper.getData(true); // true = rounded integers
        const box = [data.x, data.y, data.x + data.width, data.y + data.height];
        
        stopMarking();

        if (mode === "object") {
            await saveObjectExample(media, box);
        } else {
            await saveManualFace(media, box);
        }
    };
}

async function saveManualFace(media, box) {
    const name = await customPrompt("Who is this?", "", "Name Person");
    if (!name) return;

    try {
        const res = await fetch('/manual_add_face', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                media_id: media.id,
                name: name,
                box: box
            })
        });

        const data = await res.json();
        if (data.error) {
            customAlert("Error: " + data.error);
        } else {
            if (data.warning) {
                customAlert(`Added ${name}! ${data.warning}`);
            } else {
                customAlert(`Added ${name}! The AI is learning from this...`);
            }
            // Refresh
            const sidebar = document.getElementById("sidebar-content");
            fetchMetadata(media, sidebar, currentGallery.options);
        }
    } catch (e) {
        console.error(e);
        customAlert("Failed to add face.");
    }
}

async function saveObjectExample(media, box) {
    // Offer existing tag names in the prompt through a datalist.
    const input = document.getElementById("dialog-input");
    let options = document.getElementById("tag-name-options");
    if (!options) {
        options = document.createElement("datalist");
        options.id = "tag-name-options";
        document.body.appendChild(options);
    }
    // Several names are separated by commas, so suggest for the name after
    // the last comma and keep the names before it in each suggestion.
    const fill = async (typed) => {
        const cut = typed.lastIndexOf(",");
        const segment = typed.slice(cut + 1);
        const head = cut < 0 ? "" : typed.slice(0, cut + 1) + (segment.match(/^\s*/)[0] || " ");
        try {
            const names = await fetch(`/api/tag_names?prefix=${encodeURIComponent(segment.trim())}`).then(r => r.json());
            options.replaceChildren();
            names.forEach(n => { const o = document.createElement("option"); o.value = head + n; options.appendChild(o); });
        } catch (e) { console.error(e); }
    };
    const onInput = () => fill(input.value);
    if (input) {
        input.setAttribute("list", "tag-name-options");
        input.addEventListener("input", onInput);
    }
    fill("");

    let name;
    try {
        name = await customPrompt("What is this? Separate several names with commas.", "", "Tag an Object");
    } finally {
        if (input) {
            input.removeAttribute("list");
            input.removeEventListener("input", onInput);
        }
    }
    if (!name) return;

    // Refresh the photo's tags whatever happened: a request that failed part
    // way through may still have tagged the photo with some of the names.
    const refreshSidebar = () => {
        const sidebar = document.getElementById("sidebar-content");
        fetchMetadata(media, sidebar, currentGallery.options);
    };
    try {
        const res = await fetch("/api/custom_tag_examples", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ media_id: media.id, name: name, box: box })
        });
        const data = await res.json().catch(() => ({}));
        refreshSidebar();
        if (!res.ok || data.error) {
            customAlert("Error: " + (data.error || res.statusText));
            return;
        }
        const tags = data.tags || [{ tag_id: data.tag_id, name: data.name || name }];
        const first = tags[0];
        const message = tags.length === 1
            ? `Tagged this photo "${first.name}". Open the tag's page to set where it stops across your library?`
            : `Tagged this photo ${tags.map(t => `"${t.name}"`).join(", ")}. Each tag's line is set on its own page. `
              + `Open the page for "${first.name}" now? The others are under Custom Tags.`;
        if (await customConfirm(message, "Set the Line")) {
            window.location.href = `/custom_tags/${first.tag_id}`;
        }
    } catch (e) {
        console.error(e);
        refreshSidebar();
        customAlert("Failed to tag the object.");
    }
}

function drawFaceBoxes(img, faces) {
    const container = img.closest(".media-stage");
    // Remove existing boxes
    container.querySelectorAll('.face-box').forEach(b => b.remove());
    
    if (!faces || faces.length === 0) return;

    // Calculate rendering offsets because object-fit: contain centers the image
    const ratio = img.naturalWidth / img.naturalHeight;
    const viewWidth = img.width;
    const viewHeight = img.height;
    const viewRatio = viewWidth / viewHeight;
    
    let renderWidth, renderHeight, offsetX, offsetY;

    if (ratio > viewRatio) {
        // Image constrained by width
        renderWidth = viewWidth;
        renderHeight = viewWidth / ratio;
        offsetX = 0;
        offsetY = (viewHeight - renderHeight) / 2;
    } else {
        // Image constrained by height
        renderWidth = viewHeight * ratio;
        renderHeight = viewHeight;
        offsetX = (viewWidth - renderWidth) / 2;
        offsetY = 0;
    }

    const scale = renderWidth / img.naturalWidth;

    faces.forEach(face => {
        // Handle both old string format and new object format
        let label, box;
        if (typeof face === 'string') {
            return; // Can't draw box for legacy string tags
        } else {
            label = face.label;
            box = face.box;
        }

        if (!box || box.length < 4 || box[0] === null) return;

        const [x1, y1, x2, y2] = box;
        
        // Add element position (Flex centering) + object-fit padding (calculated offset)
        const finalX = img.offsetLeft + offsetX + (x1 * scale);
        const finalY = img.offsetTop + offsetY + (y1 * scale);

        const div = document.createElement('div');
        div.className = 'face-box';
        div.style.left = `${finalX}px`;
        div.style.top = `${finalY}px`;
        div.style.width = `${(x2 - x1) * scale}px`;
        div.style.height = `${(y2 - y1) * scale}px`;
        
        const labelSpan = document.createElement('span');
        labelSpan.className = 'face-label';
        labelSpan.textContent = label;
        div.appendChild(labelSpan);
        
        // Click to rename (Training trigger)
        div.onclick = (e) => {
            e.stopPropagation();
            correctFaceName(label, box);
        };

        container.appendChild(div);
    });
}

// Named apart from options.js renamePerson (the profile page's rename),
// which loads later and would otherwise replace this function.
async function correctFaceName(oldName, box) {
    const media = currentGallery.shown;
    const newName = await customPrompt(`Rename "${oldName}" to:`, oldName, "Correct Identity",
                                       { extraText: "Not a face" });
    if (!newName || newName === oldName || !media) return;
    if (newName === DIALOG_EXTRA) {
        await removeFace(media, box);
        return;
    }

    try {
        const res = await fetch('/correct_face_instance', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                media_id: media.id,
                old_name: oldName,
                new_name: newName,
                box: box
            })
        });

        const data = await res.json();
        if (data.error) {
            customAlert("Error: " + data.error);
        } else {
            if (data.warning) {
                customAlert(`Identity updated to ${newName}. ${data.warning}`);
            } else {
                customAlert(`Identity updated to ${newName}. The AI will use this face to improve future recognition.`);
            }
            // Refresh metadata to show new label
            const sidebar = document.getElementById("sidebar-content");
            fetchMetadata(media, sidebar, currentGallery.options);
        }
    } catch (e) {
        console.error(e);
        customAlert("Failed to update identity.");
    }
}

// Removes only the clicked box. Other faces on the photo are not touched.
async function removeFace(media, box) {
    try {
        const res = await fetch('/not_a_face', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ media_id: media.id, box: box })
        });
        const data = await res.json();
        customAlert(data.error ? "Error: " + data.error : data.message);
        fetchMetadata(media, document.getElementById("sidebar-content"), currentGallery.options);
    } catch (e) {
        console.error(e);
        customAlert("Failed to remove the face.");
    }
}

// Someone who asked their device for less movement gets none.
const calm = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// How large a picture is on the page, without the empty room around it that
// object-fit leaves, and before any zooming.
function shownSize(picture) {
    const width = picture.naturalWidth || picture.videoWidth, height = picture.naturalHeight || picture.videoHeight;
    if (!width || !height) return { width: picture.clientWidth, height: picture.clientHeight };
    const scale = Math.min(picture.clientWidth / width, picture.clientHeight / height);
    return { width: width * scale, height: height * scale };
}

const SHRINK_MS = 220;

// Where the open photo is on the screen, and a picture of it to shrink.
function takePicture() {
    const stage = document.querySelector("#media-view .media-stage:not(.beside)");
    const seen = stage?.querySelector("img, video");
    if (!seen || calm()) return null;
    const box = seen.getBoundingClientRect(), { width, height } = shownSize(seen);
    if (!width || !box.width) return null;
    const zoom = box.width / seen.clientWidth;
    let picture = seen;
    if (seen.tagName === "VIDEO") {
        picture = document.createElement("img");
        picture.src = previewUrl(currentGallery.shown);
    }
    if (seen === currentGallery.photo) currentGallery.photo = null; // keeps its picture
    picture.remove();
    return { picture, box: { left: box.left + (box.width - width * zoom) / 2, top: box.top + (box.height - height * zoom) / 2,
                             width: width * zoom, height: height * zoom } };
}

// Let the photo that was open shrink back to its place in the gallery.
function shrinkTo(tile, { picture, box }) {
    if (!tile || !tile.isConnected) return;
    tile.scrollIntoView({ block: "nearest" });
    const place = ({ left, top, width, height }) => Object.assign(picture.style, {
        left: `${left}px`, top: `${top}px`, width: `${width}px`, height: `${height}px` });
    picture.className = "shrinking";
    picture.alt = "";
    place(box);
    document.body.appendChild(picture);
    tile.classList.add("comes-back");
    void picture.offsetWidth; // it starts from there
    place(tile.getBoundingClientRect());
    setTimeout(() => {
        picture.remove();
        tile.classList.remove("comes-back");
    }, SHRINK_MS);
}

function closeModal() {
    const modal = document.getElementById("media-modal");
    const tile = currentGallery.shown && currentGallery.elements[currentGallery.currentIndex];
    const picture = tile && takePicture();
    const mediaContainer = document.getElementById("media-view");
    const sidebarContainer = document.getElementById("sidebar-content");
  
    if (mediaContainer) {
        clearView(mediaContainer);
    }

    if (sidebarContainer) {
        sidebarContainer.innerHTML = "";
    }

    if (modal) {
        modal.style.display = "none";
    }
    document.body.style.overflow = "";
    currentGallery.shown = null;
    closeDropdowns();
    toggleDetails(false);
    forgetViewer();
    if (picture) shrinkTo(tile, picture);
}

document.addEventListener("keydown", e => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const isShown = id => getComputedStyle(document.getElementById(id)).display !== "none";
    if (isShown("dialog-modal")) return; // it has the keys
    // One Escape closes one thing. A picture is cropped on other pages too.
    if (e.key === "Escape" && isShown("crop-modal")) return closeCropModal();
    if (!currentGallery.shown) return;
    if (e.key === "Escape") {
        if (document.querySelector(".dropdown:not(.hidden)")) closeDropdowns();
        else if (currentCropper) stopMarking();
        else closeModal();
    }
    // Someone types a tag, or moves through a video.
    if (currentCropper || isShown("crop-modal") || e.target.closest("input, textarea, video")) return;
    if (e.key === "ArrowLeft") goToTile(currentGallery.currentIndex - 1);
    else if (e.key === "ArrowRight") goToTile(currentGallery.currentIndex + 1);
    else if (e.key === "i") chooseDetails();
});

function openCropModal(id, type, targetName) {
    cropImage(`/media_proxy?id=${id}`, picture => saveCrop(picture, id, type, targetName));
}

// Let someone cut a square out of an image. `save` gets it as a JPEG, `done`
// is called once the window closes, saved or not.
let cropDone = null;
let forgetCrop = () => {};
function cropImage(address, save, done = null) {
    const image = document.getElementById("crop-image");
    closeCropModal();
    cropDone = done;
    image.onload = () => {
        currentCropper = new Cropper(image, {
            aspectRatio: 1,
            viewMode: 1,
            dragMode: 'move',
            autoCropArea: 1,
            restore: false,
            guides: false,
            center: false,
            highlight: false,
            cropBoxMovable: true,
            cropBoxResizable: true,
            toggleDragModeOnDblclick: false,
        });
    };
    image.onerror = () => {
        closeCropModal();
        customAlert("This picture could not be opened.", "Error");
    };
    document.getElementById("crop-confirm").onclick = () => {
        if (!currentCropper) return;
        currentCropper.getCroppedCanvas({ width: 400, height: 400, fillColor: "#fff" })
            .toBlob(picture => save(picture), 'image/jpeg', 0.9);
    };
    image.src = address;
    document.getElementById("crop-modal").style.display = "flex";
    forgetCrop = backCloses(closeCropModal);
}

function closeCropModal() {
    const image = document.getElementById("crop-image");
    document.getElementById("crop-modal").style.display = "none";
    forgetCrop();
    if (currentCropper) {
        currentCropper.destroy();
        currentCropper = null;
    }
    image.onload = image.onerror = null;
    image.removeAttribute("src");
    if (cropDone) cropDone();
    cropDone = null;
}

async function saveCrop(picture, originalId, type, targetName) {
    const formData = new FormData();
    formData.append('file', picture, 'avatar.jpg');
    formData.append('type', type);
    formData.append('target', targetName);
    formData.append('original_id', originalId);

    try {
        const res = await fetch('/api/save_avatar', {
            method: 'POST',
            body: formData
        });
        const data = await res.json();

        if (data.error) {
            customAlert(data.error, "Error");
        } else {
            closeCropModal();
            await customAlert("Updated successfully!");
            location.reload();
        }
    } catch (e) {
        console.error("Save failed:", e);
        customAlert("Failed to save image.", "Error");
    }
}
