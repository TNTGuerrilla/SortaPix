// static/info.js: everything about the photo that is open, in the panel beside
// it, or on a phone in the tray.

// Drawings that the icon font does not have, for a square of 24.
const DRAWINGS = {
    calendar: "M7 2v2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2h-2V2h-2v2H9V2zM5 10h14v10H5zm0-4h14v2H5z",
    pin: "M12 22C7 15.5 5 12 5 9a7 7 0 0 1 14 0c0 3-2 6.5-7 13zm0-10.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
    text: "M4 5h16v2H4zm0 4h16v2H4zm0 4h16v2H4zm0 4h10v2H4z"
};

function drawing(name) {
    const picture = document.createElement("span");
    picture.className = "drawing";
    picture.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${DRAWINGS[name]}"/></svg>`;
    return picture;
}

// An element with a class and what is in it. Text stays text.
function makeElement(name, className, ...content) {
    const element = document.createElement(name);
    if (className) element.className = className;
    element.append(...content);
    return element;
}

// A picture, a line and a smaller line below it.
function infoRow(icon, line, below = "") {
    const row = makeElement("div", "info-row", icon, makeElement("div", "", makeElement("div", "info-line", line), makeElement("div", "info-below", below)));
    row.say = (first, second = "") => {
        row.querySelector(".info-line").textContent = first;
        row.querySelector(".info-below").textContent = second;
    };
    return row;
}

function infoSection(title, ...content) {
    return makeElement("section", "meta-section", makeElement("h3", "", title), ...content);
}

function infoButton(icon, label, action) {
    const button = makeElement("button", "info-button", materialIcon(icon, "20px"), label);
    button.type = "button";
    button.onclick = action;
    return button;
}

// "2026:01:31 14:05:09", as cameras note it, or null. Some note only zeros.
function cameraDate(text) {
    const [, year, month, day, hour, minute] = /^(\d{4}):(\d\d):(\d\d)[ T](\d\d):(\d\d)/.exec(text || "") || [];
    if (!Number(year) || !Number(month) || !Number(day)) return null;
    return new Date(year, month - 1, day, hour, minute);
}

const dateInWords = date => [
    date.toLocaleDateString(undefined, { weekday: "short", year: "numeric", month: "long", day: "numeric" }),
    date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })
];

function sizeInWords(bytes) {
    return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(2)} GB`
        : bytes >= 1024 ** 2 ? `${(bytes / 1024 ** 2).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

// What the camera was, and how it was set, each as one line.
function cameraInWords(exif) {
    const text = value => typeof value === "string" ? value.replace(/\0/g, "").trim() : "";
    const [make, model] = [text(exif.Make), text(exif.Model)];
    const name = model.toLowerCase().startsWith(make.toLowerCase()) ? model : `${make} ${model}`;
    const number = value => typeof value === "number" && value > 0 ? value : null;
    const [opening, time, length, light] =
        [exif.FNumber, exif.ExposureTime, exif.FocalLength, exif.ISOSpeedRatings].map(number);
    return [name.trim() || text(exif.LensModel), [
        opening && `f/${+opening.toFixed(2)}`,
        time && (time < 0.4 ? `1/${Math.round(1 / time)} s` : `${+time.toFixed(1)} s`),
        length && `${+length.toFixed(1)} mm`,
        light && `ISO ${Math.round(light)}`
    ].filter(Boolean).join("   ")];
}

function fetchMetadata(media, container, options = {}) {
    // Closed, or at another photo, before a change to this one was stored.
    if (!currentGallery.leaving || currentGallery.shown.id !== media.id) return;
    const signal = currentGallery.leaving.signal;
    fetch(`/metadata/${media.id}`, { signal })
        .then(res => res.json())
        .then(data => {
            if (signal.aborted) return; // closed, or another photo is shown
            if (data.error) container.replaceChildren(makeElement("p", "info-problem", `Error: ${data.error}`));
            else showInfo(media, data, container, options, signal);
        })
        .catch(err => {
            if (signal.aborted) return;
            container.replaceChildren(makeElement("p", "info-problem", "The details could not be loaded."));
            console.error(err);
        });
}

function showInfo(media, data, container, options, signal) {
    media.name = media.name || data.filename;
    const tags = data.tags, isPhoto = !media.video;
    // These go when the file turns out not to be there.
    const needsFile = [];
    const forFile = element => {
        needsFile.push(element);
        return element;
    };

    // Known once the file has been looked at. The rows are there from the
    // start, so that nothing below them moves.
    const date = forFile(infoRow(drawing("calendar"), "..."));
    const camera = forFile(infoRow(materialIcon("photo_camera", "24px"), "..."));
    const file = infoRow(materialIcon("image", "24px"), data.filename || "Unknown file", "...");
    const everything = makeElement("div", "");
    container.replaceChildren(date, ...(isPhoto ? [camera] : []), file);

    // A file that is still being analyzed, or was skipped, has no tags to edit.
    if (tags) {
        const people = infoSection("People", peopleChips(tags.faces || [], isPhoto));
        if (isPhoto) people.append(forFile(infoButton("person_add", "Add a face", () => enableManualSelection(media))));
        if (isPhoto || (tags.faces || []).length) container.append(people);

        renderObjectTags(container, media, tags.objects || [], data.suggestions || [], options);
        const objects = container.lastElementChild;
        if (isPhoto) objects.append(forFile(infoButton("sell", "Tag an object", () => enableManualSelection(media, "object"))));
        [["Scene", tags.scenes], ["Colors", tags.colors]].filter(([, some]) => some?.length).forEach(([label, some]) =>
            objects.append(makeElement("div", "meta-item", makeElement("span", "", label), makeElement("span", "", some.join(", ")))));
        if (tags.text?.length) container.append(infoSection("Text", makeElement("p", "info-text", tags.text.join(" "))));
    }
    currentGallery.drawMap = () => {};
    if (data.gps) container.append(placeSection(media, data.gps));
    container.append(everything);

    const leaveOut = text => {
        needsFile.forEach(element => element.remove());
        file.say(data.filename || "Unknown file", text);
        currentGallery.unavailable = true; // so there is nothing to download
        showUnavailable(media, text);
    };
    if (data.unavailable) {
        leaveOut(data.unavailable);
        return;
    }
    showFileDetails(media, { date, camera, file, everything }, signal, leaveOut);

    const img = currentGallery.photo;
    if (img && tags?.faces) {
        // While something is marked, the photo is hidden and has no size.
        const draw = () => { if (img.isConnected && !currentCropper) drawFaceBoxes(img, tags.faces); };
        // Once the full photo is there, and when its size on the page changes.
        img.addEventListener("load", draw, { signal });
        const watch = new ResizeObserver(draw);
        watch.observe(document.getElementById("media-view"));
        watch.observe(img);
        signal.addEventListener("abort", () => watch.disconnect());
        draw();
    }
}

// The names of those in the photo. Choosing one corrects it.
function peopleChips(faces, isPhoto) {
    const chips = makeElement("div", "tag-chips");
    faces.forEach(face => {
        const name = typeof face === "string" ? face : face.label;
        const hasBox = isPhoto && face.box?.length === 4 && face.box[0] !== null;
        const chip = makeElement(hasBox ? "button" : "span", "tag-chip person", materialIcon("face", "18px"), makeElement("span", "", name));
        if (hasBox) {
            chip.type = "button";
            chip.title = "Correct this name";
            chip.onclick = () => correctFaceName(name, face.box);
        }
        chips.append(chip);
    });
    if (!faces.length) chips.append(makeElement("span", "tag-empty", "Nobody found"));
    return chips;
}

function renderObjectTags(container, media, objects, suggestions, options) {
    const section = document.createElement("div");
    section.className = "meta-section";

    const heading = document.createElement("h3");
    heading.textContent = "Tags";
    section.appendChild(heading);

    const chips = document.createElement("div");
    chips.className = "tag-chips";
    if (objects.length === 0) {
        const none = document.createElement("span");
        none.className = "tag-empty";
        none.textContent = "No tags yet";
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

// Fill in what only the file can tell.
async function showFileDetails(media, { date, camera, file, everything }, signal, leaveOut) {
    let details = {};
    try {
        const res = await fetch(`/file_details/${media.id}`, { signal });
        details = await res.json();
        if (signal.aborted) return;
        if (res.status === 404) return leaveOut(details.detail);
    } catch (err) {
        if (signal.aborted) return;
        console.error(err);
    }
    const exif = details.exif || {};
    const taken = cameraDate(exif.DateTimeOriginal);
    if (taken) date.say(...dateInWords(taken));
    else if (details.modified) {
        const [day, time] = dateInWords(new Date(details.modified * 1000));
        date.say(day, `${time}, from the file`);
    } else date.remove();

    const [name, settings] = cameraInWords(exif);
    if (name || settings) camera.say(name || "Camera", settings);
    else camera.remove();

    const [width, height] = details.dimensions || [];
    file.say(file.querySelector(".info-line").textContent, [
        width && width * height >= 100000 && `${(width * height / 1e6).toFixed(1)} MP`,
        width && `${width} x ${height}`,
        details.size_bytes !== undefined && sizeInWords(details.size_bytes)
    ].filter(Boolean).join("   "));

    const noted = Object.entries(exif);
    if (!noted.length) return;
    everything.append(makeElement("details", "info-everything", makeElement("summary", "", "Everything the camera noted"),
        ...noted.map(([key, value]) => makeElement("div", "meta-item", makeElement("span", "", key),
            makeElement("span", "", Array.isArray(value) ? value.join(", ") : String(value))))));
}

// Where a photo was taken: a small map that leads to the Map page. The map is
// only asked for while the details are open.
function placeSection(media, { Latitude: lat, Longitude: lng }) {
    const link = makeElement("a", "info-map-link", drawing("pin"), makeElement("span", "", "Show on the map"));
    link.href = `/map#${media.id}`;
    link.onclick = event => {
        // On the Map page itself there is no page to go to.
        if (!window.showPlaceOf || event.ctrlKey || event.metaKey || event.shiftKey) return;
        event.preventDefault();
        closeMedia();
        showPlaceOf(media.id);
    };
    const place = makeElement("div", "info-map", link);
    currentGallery.drawMap = async () => {
        currentGallery.drawMap = () => {};
        await loadMapParts();
        // Not by the signal, which also ends when only the file is missing.
        if (place.isConnected && currentGallery.shown?.id === media.id) smallMap.show(place, [lng, lat]);
    };
    if (infoIsOpen()) currentGallery.drawMap();
    return infoSection("Place", place);
}

let mapParts = null;
function loadMapParts() {
    if (window.maplibregl) return Promise.resolve();
    mapParts ??= Promise.all(MAP_PARTS.map(address => new Promise(done => {
        const isScript = address.includes(".js");
        const element = document.createElement(isScript ? "script" : "link");
        element.onload = element.onerror = done;
        if (!isScript) element.rel = "stylesheet";
        element[isScript ? "src" : "href"] = address;
        document.head.append(element);
    })));
    return mapParts;
}

// One map for all photos: a browser allows only a few.
const smallMap = {
    map: null,
    box: null,
    show(place, center) {
        if (!this.map && !this.make(place, center)) return;
        this.box.hidden = false;
        place.prepend(this.box);
        this.map.resize();
        this.map.jumpTo({ center });
    },
    make(place, center) {
        if (!canDraw()) return false;
        this.box = makeElement("div", "info-map-box");
        place.prepend(this.box);
        const map = this.map = new maplibregl.Map({
            container: this.box, style: mapStyle(), center, zoom: 11, interactive: false,
            attributionControl: { compact: true } // the map brings its own sources
        });
        // Folded behind its button, or it covers half of the map.
        map.once("load", () => this.box.querySelectorAll(".maplibregl-compact-show").forEach(sources => {
            sources.classList.remove("maplibregl-compact-show");
            sources.removeAttribute("open");
        }));
        let arrived = false;
        map.on("sourcedata", event => { arrived ||= event.tile?.state === "loaded"; });
        // Without the internet only the link stays. The next photo tries again.
        map.on("error", () => {
            if (arrived || this.map !== map) return;
            this.box.remove();
            this.map = null;
            setTimeout(() => map.remove());
        });
        followTheme(map);
        return true;
    }
};
