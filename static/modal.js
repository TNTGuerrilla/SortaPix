// static/modal.js

let currentCropper = null;
let currentGallery = {
    tiles: [],
    elements: [],   // the tiles on the page that `tiles` stands for
    shown: null,
    currentIndex: -1,
    options: {},
    photo: null,    // the full photo, which may still be loading
    leaving: null   // ends the requests for what is shown
};
// How long the full photo may take before the viewer says that it is loading.
const PATIENCE_MS = 4000;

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
    currentGallery.currentIndex = currentGallery.tiles.findIndex(t => t.id === id);
    currentGallery.options = options;
    forgetViewer();
    forgetViewer = backCloses(closeModal);
    // The map and other pages without tiles open a photo by its number alone.
    renderModalContent(currentGallery.tiles[currentGallery.currentIndex] || { id, name: "", video: isVideo }, options);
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

// On a phone, what is beside the photo on a computer is a tray that comes up
// over its lower part. Its size is up to gestures.js.
let forgetDetails = () => {};
function toggleDetails(open = !document.getElementById("media-modal").classList.contains("with-details")) {
    document.getElementById("media-modal").classList.toggle("with-details", open);
    document.getElementById("viewer-details").setAttribute("aria-expanded", String(open));
    forgetDetails();
    forgetDetails = open ? backCloses(() => toggleDetails(false)) : () => {};
    trayMoves(open);
}

function toggleViewerMenu(button) {
    fillMenu(document.getElementById("viewer-menu"), currentGallery.shown,
        currentGallery.elements[currentGallery.currentIndex] || null);
    toggleDropdown(button);
}

// `ready` is a preview of it that is on the screen already, after a swipe.
function renderModalContent(media, options, ready = null) {
    // The photo on screen: a stack member picked in the strip, not always
    // the tile at currentIndex.
    currentGallery.shown = media;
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

    // Add Navigation Buttons
    const navOverlay = document.createElement("div");
    navOverlay.className = "nav-overlay";
    navOverlay.style.position = "absolute";
    navOverlay.style.top = "0";
    navOverlay.style.left = "0";
    navOverlay.style.width = "100%";
    navOverlay.style.height = "100%";
    navOverlay.style.pointerEvents = "none";
    navOverlay.style.display = "flex";
    navOverlay.style.justifyContent = "space-between";
    navOverlay.style.alignItems = "center";
    navOverlay.style.padding = "0 20px";
    
    const prevBtn = document.createElement("button");
    prevBtn.className = "nav-btn";
    prevBtn.setAttribute("aria-label", "Previous");
    prevBtn.innerHTML = "<span class='material-symbols-outlined'>arrow_back_ios</span>";
    prevBtn.onclick = (e) => { e.stopPropagation(); prevMedia(); };
    prevBtn.style.pointerEvents = "auto";
    prevBtn.style.background = "rgba(0,0,0,0.5)";
    prevBtn.style.border = "none";
    prevBtn.style.color = "white";
    prevBtn.style.borderRadius = "50%";
    prevBtn.style.width = "48px";
    prevBtn.style.height = "48px";
    prevBtn.style.cursor = "pointer";
    prevBtn.style.display = "flex";
    prevBtn.style.alignItems = "center";
    prevBtn.style.justifyContent = "center";
    
    const nextBtn = document.createElement("button");
    nextBtn.className = "nav-btn";
    nextBtn.setAttribute("aria-label", "Next");
    nextBtn.innerHTML = "<span class='material-symbols-outlined'>arrow_forward_ios</span>";
    nextBtn.onclick = (e) => { e.stopPropagation(); nextMedia(); };
    nextBtn.style.pointerEvents = "auto";
    nextBtn.style.background = "rgba(0,0,0,0.5)";
    nextBtn.style.border = "none";
    nextBtn.style.color = "white";
    nextBtn.style.borderRadius = "50%";
    nextBtn.style.width = "48px";
    nextBtn.style.height = "48px";
    nextBtn.style.cursor = "pointer";
    nextBtn.style.display = "flex";
    nextBtn.style.alignItems = "center";
    nextBtn.style.justifyContent = "center";

    if (currentGallery.currentIndex > 0) navOverlay.appendChild(prevBtn);
    else navOverlay.appendChild(document.createElement("div")); // spacer

    if (currentGallery.currentIndex < currentGallery.tiles.length - 1) navOverlay.appendChild(nextBtn);
    else navOverlay.appendChild(document.createElement("div")); // spacer

    // The photo and what is drawn on it, which move and grow together.
    const stage = document.createElement("div");
    stage.className = "media-stage";
    mediaContainer.append(stage, navOverlay);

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
    stopMarking();
    stopGestures();
    if (currentGallery.leaving) currentGallery.leaving.abort();
    if (currentGallery.photo) currentGallery.photo.removeAttribute("src");
    currentGallery.leaving = currentGallery.photo = null;
    const video = container.querySelector("video");
    if (video) {
        video.pause();
        video.replaceChildren();
        video.load();
    }
    container.innerHTML = "";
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

function prevMedia(ready = null) {
    if (currentGallery.currentIndex > 0) {
        currentGallery.currentIndex--;
        renderModalContent(currentGallery.tiles[currentGallery.currentIndex], currentGallery.options, ready);
    }
}

function nextMedia(ready = null) {
    if (currentGallery.currentIndex < currentGallery.tiles.length - 1) {
        currentGallery.currentIndex++;
        renderModalContent(currentGallery.tiles[currentGallery.currentIndex], currentGallery.options, ready);
    }
}

// The folded members of the current tile's stack, or null.
function currentStack() {
    const tile = currentGallery.tiles[currentGallery.currentIndex];
    return tile && tile.stack.length ? [tile, ...tile.stack] : null;
}

function renderStackStrip(container, shown) {
    const folded = currentStack();
    if (!folded) return;
    const strip = document.createElement("div");
    // At the bottom the strip would cover a video's native controls.
    strip.className = "stack-strip" + (shown.video ? " over-video" : "");
    strip.addEventListener("click", e => e.stopPropagation());

    const items = document.createElement("div");
    items.className = "stack-strip-items";
    const addItem = (media, dimmed) => {
        const button = document.createElement("button");
        button.className = "stack-strip-item" + (media.id === shown.id ? " current" : "") + (dimmed ? " dimmed" : "");
        button.title = media.name;
        const img = document.createElement("img");
        img.alt = "";
        img.src = previewUrl(media);
        button.appendChild(img);
        button.onclick = () => renderModalContent(media, currentGallery.options);
        items.appendChild(button);
    };
    folded.forEach(media => addItem(media, false));
    strip.appendChild(items);

    const actions = document.createElement("div");
    actions.className = "stack-strip-actions";
    const action = (label, handler) => {
        const b = document.createElement("button");
        b.textContent = label;
        b.onclick = handler;
        actions.appendChild(b);
        return b;
    };
    const showAll = action("Show all", async () => {
        const data = await fetch(`/api/stack?id=${folded[0].id}`).then(r => r.json());
        const known = new Set(folded.map(media => media.id));
        (data.members || []).filter(media => !known.has(media.id)).forEach(media => addItem(media, true));
        showAll.remove();
    });
    showAll.hidden = true;
    fetch(`/api/stack?id=${folded[0].id}`).then(r => r.json()).then(data => {
        const total = (data.members || []).length;
        if (total > folded.length) {
            showAll.textContent = `Show all ${total}`;
            showAll.hidden = false;
        }
    }).catch(e => console.error(e));

    const post = async (url, message) => {
        if (!(await customConfirm(message, "Stacks"))) return;
        const res = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ media_id: shown.id })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) { customAlert("Error: " + (data.error || res.statusText)); return; }
        window.location.reload();
    };
    action("Remove from stack", () => post("/api/stacks/remove",
        "Take this photo out of its stack? It will not be stacked with these photos again unless you stack them yourself."));
    action("Unstack all", () => post("/api/stacks/unstack",
        "Separate every photo in this stack? They will not be stacked together again unless you stack them yourself."));
    strip.appendChild(actions);
    container.appendChild(strip);
}

function fetchMetadata(media, container, options = {}) {
    // Closed, or at another photo, before a change to this one was stored.
    if (!currentGallery.leaving || currentGallery.shown.id !== media.id) return;
    const signal = currentGallery.leaving.signal;
    fetch(`/metadata/${media.id}`, { signal })
    .then(res => res.json())
    .then(data => {
        if (signal.aborted) return; // closed, or another photo is shown

        if (data.error) {
            container.innerHTML = `<p style="color: red;">Error: ${data.error}</p>`;
            return;
        }
        
        container.innerHTML = ""; // Clear loading text
        media.name = media.name || data.filename;

        // Title
        const title = document.createElement("h2");
        title.textContent = data.filename || "Unknown File";
        title.style.marginBottom = "1.5rem";
        title.style.fontSize = "1.2rem";
        title.style.wordBreak = "break-all";
        container.appendChild(title);

        // Conditional Buttons
        const isImage = !media.video && !data.unavailable;
        // Goes when the file turns out not to be there.
        const needsFile = [];
        
        if (isImage) {
            if (options.person) {
                const btn = document.createElement("button");
                btn.className = "icon-btn";
                btn.style.width = "100%";
                btn.style.marginBottom = "12px";
                btn.style.background = "var(--bg-secondary)";
                btn.style.border = "1px solid var(--wireframe)";
                btn.style.color = "var(--text-primary)";
                btn.style.borderRadius = "8px";
                btn.style.gap = "8px";
                btn.innerHTML = `<span class="material-symbols-outlined">face</span><span>Set as Profile Pic</span>`;
                btn.onclick = () => openCropModal(media.id, 'person', options.person);
                needsFile.push(btn);
                container.appendChild(btn);
            }
            
            if (options.album) {
                const btn = document.createElement("button");
                btn.className = "icon-btn";
                btn.style.width = "100%";
                btn.style.marginBottom = "12px";
                btn.style.background = "var(--bg-secondary)";
                btn.style.border = "1px solid var(--wireframe)";
                btn.style.color = "var(--text-primary)";
                btn.style.borderRadius = "8px";
                btn.style.gap = "8px";
                btn.innerHTML = `<span class="material-symbols-outlined">photo_album</span><span>Set as Album Cover</span>`;
                btn.onclick = () => openCropModal(media.id, 'album', options.album);
                needsFile.push(btn);
                container.appendChild(btn);
            }
        }

        // Download Button
        const downloadBtn = document.createElement("a");
        downloadBtn.href = `/download/${media.id}`;
        downloadBtn.className = "icon-btn";
        downloadBtn.style.width = "100%";
        downloadBtn.style.marginBottom = "24px";
        downloadBtn.style.background = "var(--accent-primary)";
        downloadBtn.style.color = "var(--bg-primary)";
        downloadBtn.style.borderRadius = "8px";
        downloadBtn.style.textDecoration = "none";
        downloadBtn.style.gap = "8px";
        downloadBtn.innerHTML = `
            <span class="material-symbols-outlined">download</span>
            <span style="font-weight: 500;">Download Original</span>
        `;
        needsFile.push(downloadBtn);
        if (!data.unavailable) container.appendChild(downloadBtn);

        // Add Missing Face Button
        const addFaceBtn = document.createElement("button");
        addFaceBtn.className = "icon-btn";
        addFaceBtn.style.width = "100%";
        addFaceBtn.style.marginBottom = "24px";
        addFaceBtn.style.background = "rgba(255, 255, 255, 0.05)";
        addFaceBtn.style.border = "1px solid var(--wireframe)";
        addFaceBtn.style.color = "var(--text-secondary)";
        addFaceBtn.style.borderRadius = "8px";
        addFaceBtn.style.gap = "8px";
        addFaceBtn.innerHTML = `
            <span class="material-symbols-outlined">person_add</span>
            <span>Add Missing Face</span>
        `;
        addFaceBtn.onclick = () => enableManualSelection(media);
        needsFile.push(addFaceBtn);
        if (!data.unavailable) container.appendChild(addFaceBtn);

        if (isImage) {
            const tagObjectBtn = document.createElement("button");
            tagObjectBtn.className = "icon-btn";
            tagObjectBtn.style.width = "100%";
            tagObjectBtn.style.marginBottom = "24px";
            tagObjectBtn.style.background = "rgba(255, 255, 255, 0.05)";
            tagObjectBtn.style.border = "1px solid var(--wireframe)";
            tagObjectBtn.style.color = "var(--text-secondary)";
            tagObjectBtn.style.borderRadius = "8px";
            tagObjectBtn.style.gap = "8px";
            tagObjectBtn.innerHTML = `
                <span class="material-symbols-outlined">sell</span>
                <span>Tag an object</span>
            `;
            tagObjectBtn.onclick = () => enableManualSelection(media, "object");
            needsFile.push(tagObjectBtn);
            container.appendChild(tagObjectBtn);
        }

        const addSection = (title, obj) => {
            if (!obj || Object.keys(obj).length === 0) return;
            const section = document.createElement("div");
            section.className = "meta-section";
            
            const heading = document.createElement("h3");
            heading.textContent = title;
            section.appendChild(heading);
            
            Object.entries(obj).forEach(([key, value]) => {
                const row = document.createElement("div");
                row.className = "meta-item";
                
                const label = document.createElement("span");
                label.textContent = key;
                
                const val = document.createElement("span");
                
                if (key === "faces" && Array.isArray(value)) {
                    // Extract labels from face objects
                    const names = value.map(f => typeof f === 'string' ? f : f.label);
                    val.textContent = names.join(", ");
                } else {
                    val.textContent = Array.isArray(value) ? value.join(", ") : value;
                }
                
                row.appendChild(label);
                row.appendChild(val);
                section.appendChild(row);
            });
  
            container.appendChild(section);
            return section;
        };

        // Known once the file has been looked at. The rows are there from the
        // start, so that nothing below them moves.
        const fileRows = data.unavailable ? null : addSection("File Info", {
            "Size": "...", "Created": "...", "Modified": "...", ...(media.video ? {} : { "Dimensions": "..." })
        });
        // Objects get their own editable section; faces, scenes, colors, and
        // text keep the plain rows. Skipped entirely when the file has no
        // database record yet (still being analyzed, or skipped), since the
        // add/remove/confirm form has no photo to edit.
        if (data.tags) {
            const { objects, ...otherTags } = data.tags;
            addSection("Analysis Tags", otherTags);
            renderObjectTags(container, media, objects || [], data.suggestions || [], options);
        }
        addSection("GPS Data", data.gps);

        const leaveOut = text => {
            needsFile.forEach(button => button.remove());
            if (fileRows) fileRows.remove();
            showUnavailable(media, text);
        };
        if (data.unavailable) {
            leaveOut(data.unavailable);
            return;
        }
        showFileDetails(media, fileRows, signal, leaveOut, exif => addSection("EXIF Data", exif));

        // Draw Faces if image
        const img = currentGallery.photo;
        if (img && data.tags && data.tags.faces) {
            const draw = () => { if (img.isConnected) drawFaceBoxes(img, data.tags.faces); };
            draw();
            // Once the full photo is there, and when its size on the page changes
            img.addEventListener('load', draw, { signal });
            window.addEventListener('resize', draw, { signal });
        }
    })
    .catch(err => {
        if (signal.aborted) return;
        if (container) container.innerHTML = `<p style="color: red;">Failed to load metadata.</p>`;
        console.error(err);
    });
}

// Fill in what only the file can tell.
async function showFileDetails(media, rows, signal, leaveOut, addExif) {
    const setRow = (label, text) => {
        const row = [...rows.querySelectorAll(".meta-item")].find(one => one.firstChild.textContent === label);
        if (!row) return;
        if (text) row.lastChild.textContent = text;
        else row.remove();
    };
    const formatDate = ts => ts && new Date(ts * 1000).toLocaleString();
    let details = {};
    try {
        const res = await fetch(`/file_details/${media.id}`, { signal });
        details = await res.json();
        if (signal.aborted) return;
        if (res.status === 404) {
            leaveOut(details.detail);
            return;
        }
    } catch (err) {
        if (signal.aborted) return;
        console.error(err);
    }
    setRow("Size", details.size_bytes !== undefined && (details.size_bytes / 1024 / 1024).toFixed(2) + " MB");
    setRow("Created", formatDate(details.created));
    setRow("Modified", formatDate(details.modified));
    setRow("Dimensions", details.dimensions && `${details.dimensions[0]} x ${details.dimensions[1]}`);
    addExif(details.exif);
}

// The file cannot be opened now, so show its preview and say why.
function showUnavailable(media, text) {
    const view = document.getElementById("media-view");
    if (!currentGallery.shown || currentGallery.shown.id !== media.id) return;
    const strip = view.querySelector(".stack-strip"), overlay = view.querySelector(".nav-overlay");
    clearView(view);
    // Changing a tag asks for the details again.
    currentGallery.leaving = new AbortController();
    const stage = document.createElement("div");
    stage.className = "media-stage";
    view.appendChild(stage);
    if (overlay) view.appendChild(overlay);
    showPreview(stage, media);
    if (strip) view.appendChild(strip);
    showNote(text);
}

function renderObjectTags(container, media, objects, suggestions, options) {
    const section = document.createElement("div");
    section.className = "meta-section";

    const heading = document.createElement("h3");
    heading.textContent = "Objects";
    section.appendChild(heading);

    const chips = document.createElement("div");
    chips.className = "tag-chips";
    if (objects.length === 0) {
        const none = document.createElement("span");
        none.className = "tag-empty";
        none.textContent = "No objects tagged";
        chips.appendChild(none);
    }
    objects.forEach(tag => {
        chips.appendChild(makeTagChip(tag, "close", "Remove tag",
            () => editTag(media, tag, "remove", container, options)));
    });
    section.appendChild(chips);

    if (suggestions.length) {
        const subheading = document.createElement("div");
        subheading.className = "tag-subheading";
        subheading.textContent = "Suggestions";
        section.appendChild(subheading);

        const suggestionChips = document.createElement("div");
        suggestionChips.className = "tag-chips";
        suggestions.forEach(s => {
            const label = `Confirm tag (${Math.round(s.confidence * 100)}% sure)`;
            suggestionChips.appendChild(makeTagChip(s.tag, "add", label,
                () => editTag(media, s.tag, "confirm", container, options), true));
        });
        section.appendChild(suggestionChips);
    }

    const form = document.createElement("form");
    form.className = "tag-add";
    const input = document.createElement("input");
    input.type = "text";
    input.placeholder = "Add a tag";
    input.maxLength = 64;
    input.setAttribute("aria-label", "Add a tag");
    const addBtn = document.createElement("button");
    addBtn.type = "submit";
    addBtn.className = "tag-chip-action";
    addBtn.title = "Add tag";
    addBtn.setAttribute("aria-label", "Add tag");
    addBtn.innerHTML = `<span class="material-symbols-outlined">add</span>`;
    form.append(input, addBtn);
    form.onsubmit = e => {
        e.preventDefault();
        const tag = input.value.trim();
        if (tag) editTag(media, tag, "add", container, options);
    };
    section.appendChild(form);

    container.appendChild(section);
}

function makeTagChip(text, icon, actionLabel, onAction, isSuggestion = false) {
    const chip = document.createElement("span");
    chip.className = isSuggestion ? "tag-chip suggestion" : "tag-chip";

    const label = document.createElement("span");
    label.textContent = text;
    label.title = text;

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "tag-chip-action";
    btn.title = actionLabel;
    btn.setAttribute("aria-label", `${actionLabel}: ${text}`);
    btn.innerHTML = `<span class="material-symbols-outlined">${icon}</span>`;
    btn.onclick = onAction;

    chip.append(label, btn);
    return chip;
}

async function editTag(media, tag, action, container, options) {
    try {
        const res = await fetch('/tags', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ media_id: media.id, tag, action })
        });
        const data = await res.json();
        if (!res.ok || data.error) {
            customAlert("Error: " + (data.error || res.statusText));
            return;
        }
        fetchMetadata(media, container, options);
    } catch (e) {
        console.error(e);
        customAlert("Failed to update tag.");
    }
}

function enableManualSelection(media, mode = "face") {
    const img = currentGallery.photo;
    if (!img) return;
    if (!img.isConnected) {
        customAlert("The full photo is still loading. Try again in a moment.");
        return;
    }

    toggleDetails(false); // the whole photo, to mark something in it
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

// Close modal on escape key or navigate
document.addEventListener('keydown', (e) => {
    const modal = document.getElementById("media-modal");
    if (!modal || modal.style.display === "none") return;

    if (e.key === 'Escape') {
        closeModal();
        closeCropModal();
    } else if (e.key === 'ArrowLeft') {
        prevMedia();
    } else if (e.key === 'ArrowRight') {
        nextMedia();
    }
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
