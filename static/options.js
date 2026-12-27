// static/options.js

// options button
function toggleDropdown(button) {
    const thumb = button.closest(".thumb") || button.closest(".album-card");
    const dropdown = button.nextElementSibling;
    const wasHidden = dropdown.classList.contains("hidden");
    closeDropdowns();
    if (wasHidden) {
        dropdown.classList.remove("hidden");
        if (thumb) thumb.classList.add("open");
        keepInView(dropdown);
        forgetDropdown = backCloses(closeDropdowns);
    }
}

// Move a menu that would go over the edge of what it scrolls with.
function keepInView(dropdown) {
    dropdown.style.translate = "";
    const box = dropdown.closest("#area-scroll, .content-area");
    if (!box || isMobile()) return;
    const menu = dropdown.getBoundingClientRect(), edge = box.getBoundingClientRect();
    const left = Math.min(0, edge.left + box.clientWidth - 4 - menu.right);
    const up = Math.max(edge.top - menu.top, Math.min(0, edge.bottom - 4 - menu.bottom));
    dropdown.style.translate = `${left}px ${Math.min(0, up)}px`;
}

let forgetDropdown = () => {};
function closeDropdowns() {
    forgetDropdown();
    document.querySelectorAll(".dropdown").forEach(d => d.classList.add("hidden"));
    document.querySelectorAll(".thumb, .album-card").forEach(t => t.classList.remove("open"));
}

// Choosing something in a menu closes it.
document.addEventListener("click", e => {
    if (e.target.closest(".dropdown button")) closeDropdowns();
}, true);

// The preview of one photo or video.
function previewUrl(media) {
    return `/${media.video ? "video_thumb" : "image_thumb"}?id=${media.id}`;
}

// add a photo to an album
async function addToAlbum(media) {
    const album = await customPrompt("Enter album name to add this media to:");
    if (!album) return;
    
    fetch(`/add_to_album`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ media_id: media.id, album })
    })
    .then(res => res.json())
    .then(data => {
        if (data.error) {
            customAlert(data.error, "Error");
        }
        // no success popup
    });
}

// open file location
function openDirectory(media) {
    fetch(`/open_directory?id=${media.id}`, { method: "POST" })
    .then(res => res.json())
    .then(data => {
        if (data.error) {
            customAlert(data.error, "Error");
        }
        // no success popup
      });
    }
    
// Where the file is, for someone whose device is connected to the same drives.
async function copyAddress(media) {
    let address;
    try {
        const res = await fetch(`/metadata/${media.id}`);
        address = (await res.json()).address;
    } catch (error) {
        console.error("Address error:", error);
    }
    if (!address) return customAlert("The address could not be loaded.", "Error");
    try {
        await navigator.clipboard.writeText(address);
        showToast("Address copied.");
    } catch {
        // Browsers offer no clipboard on a plain http:// address.
        customPrompt("Copy this address by hand:", address, "Address");
    }
}

  // Photos and videos that look like this one.
  function handleViewSimilar(media) {
    window.location.href = `/similar?id=${media.id}`;
  }
  
  
// Post JSON. Returns the answer, or null after showing what went wrong.
async function postJson(url, body) {
    try {
        const res = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body)
        });
        const data = await res.json();
        if (res.ok) return data;
        customAlert(typeof data.error === "string" ? data.error : "That did not work. Please try again.", "Error");
    } catch (e) {
        console.error(e);
        customAlert("SortaPix could not be reached.", "Error");
    }
    return null;
}

// Take photos out of view: for whoever is signed in, or for everyone. Without a
// login both mean everyone. Of a stack only the photo on the tile is hidden, and
// the next one takes its place.
function hideMedia(media, tile) {
    return hideTiles([tile], false, [media.id]);
}

function hideForEveryone(media, tile) {
    return hideTiles([tile], true, [media.id]);
}

const tileId = tile => Number(tile.dataset.id);

function hiddenMessage(forEveryone) {
    return SIGNED_IN && !forEveryone ? "Hidden for you. Others still see it." : "Hidden for everyone.";
}

// Take photos off the page, each in one of these tiles. What is left of a stack
// stays in its place. A photo opened from the map has no tile. Returns a
// function that puts them back.
function takeAway(chosen, ids) {
    const groups = new Set(chosen.map(tile => tile?.closest(".date-group")).filter(Boolean));
    const swapped = chosen.map((tile, i) => [tile, ids[i]]).filter(([tile]) => tile).map(([tile, id]) => {
        const top = tileMedia(tile);
        const [next, ...rest] = [top, ...top.stack].filter(media => media.id !== id);
        const instead = next
            ? buildThumb({ ...next, stack: rest }, JSON.parse(tile.dataset.options || "{}"))
            : document.createComment("hidden");
        tile.replaceWith(instead);
        return [tile, instead];
    });
    const gone = swapped.filter(([, instead]) => instead.nodeType === Node.COMMENT_NODE).length;
    const tidy = (change) => {
        groups.forEach(group => group.classList.toggle("hidden", !group.querySelector(".thumb")));
        // The lazy loader counts tiles to know where to go on.
        window.dispatchEvent(new CustomEvent("tiles-changed", { detail: change }));
    };
    tidy(-gone);
    const move = viewerMovesOn(ids);
    return () => {
        // The tiles of the page may have been renewed since.
        const lost = swapped.some(([, instead]) => !instead.isConnected);
        swapped.forEach(([tile, instead]) => instead.replaceWith(tile));
        tidy(gone);
        viewerGoesBack(move);
        if (lost) renewTiles();
    };
}

function stillShown(others) {
    return others === 1 ? " 1 similar photo is still shown." : others ? ` ${others} similar photos are still shown.` : "";
}

async function hideTiles(chosen, forEveryone = false, ids = chosen.map(tileId)) {
    const data = await postJson("/hide", { ids, for_everyone: forEveryone });
    if (!data) return;
    const putBack = takeAway(chosen, ids);
    showToast(hiddenMessage(forEveryone) + stillShown(data.still_in_stack), {
        label: "Undo",
        action: async () => {
            if (await postJson("/restore", { ids, for_everyone: forEveryone })) putBack();
        }
    });
}

// Move the files of photos to the trash. Like hiding, it takes one photo and
// not the rest of its stack.
function deleteFile(media, tile) {
    return deleteTiles([tile], [media.id]);
}

function sureToDelete(count) {
    const one = count === 1;
    return showDialog(one ? "Delete this file?" : `Delete ${count} files?`,
        (one ? "The file moves to a trash folder next to your photos and is erased after 30 days. Until then, it can be "
            : "The files move to a trash folder next to your photos and are erased after 30 days. Until then, they can be ")
        + "restored on the Hidden page. This is for everyone. To only take photos out of view, use Hide.",
        { confirmText: "Delete", safe: true });
}

async function deleteTiles(chosen, ids = chosen.map(tileId)) {
    if (!(await sureToDelete(chosen.length))) return;
    const data = await postJson("/delete", { ids });
    if (!data) return;
    const gone = chosen.filter((_tile, i) => data.done.includes(ids[i]));
    if (gone.length) {
        const others = gone.reduce((sum, tile) => sum + (tile ? tileMedia(tile).stack.length : 0), 0);
        const putBack = takeAway(gone, ids.filter(id => data.done.includes(id)));
        showToast((gone.length === 1 ? "File deleted." : `${gone.length} files deleted.`) + stillShown(others), {
            label: "Undo",
            action: async () => {
                const undone = await postJson("/undelete", { ids: data.done });
                if (!undone) return;
                if (undone.problems.length) {
                    await showProblems(undone.problems, "Not restored");
                    return renewTiles();
                }
                putBack();
            }
        });
    }
    showProblems(data.problems, "Not deleted");
}

// What went wrong with some photos, each reason once.
function showProblems(problems, title) {
    if (!problems.length) return;
    const reasons = [...new Set(problems.map(problem => problem.error))];
    const more = reasons.length > 3 ? ` There are ${reasons.length - 3} more reasons.` : "";
    return customAlert((problems.length > 1 ? `${problems.length} files: ` : "") + reasons.slice(0, 3).join(" ") + more, title);
}

    // rename file
    async function renameFile(media) {
        const newName = await customPrompt(
            "Enter a new name. The file itself keeps its name, and leaving this empty brings that back.", media.name);
        if (newName === null || newName === media.name) return;
        const data = await postJson("/rename_file", { id: media.id, new_name: newName });
        if (!data) return;
        showToast(data.message);
        await renewTiles();
        const { shown, options } = currentGallery;
        if (shown?.id === media.id) fetchMetadata(shown, document.getElementById("sidebar-content"), options);
    }
    

const THUMB_ACTIONS = [
    ["Add to Album", addToAlbum],
    ON_HOST ? ["Show in Folder", openDirectory] : ["Copy Address", copyAddress],
    ["View Similar", handleViewSimilar],
    ["Hide", hideMedia],
    ...(SIGNED_IN ? [["Hide for everyone", hideForEveryone]] : []),
    ["Rename", renameFile],
    ...(CAN_DELETE ? [["Delete file", deleteFile]] : []),
];

// What can be done with a photo or video, which is in this tile of the page.
function mediaActions(media, tile) {
    return THUMB_ACTIONS.map(([label, action]) => ({ label, action: () => action(media, tile) }));
}

function fillMenu(menu, media, tile) {
    menu.replaceChildren(...mediaActions(media, tile).map(({ label, action }) => {
        const item = document.createElement("button");
        item.textContent = label;
        item.onclick = action;
        return item;
    }));
}

// A button in the menu of a tile that came with the page.
function thumbAction(button, action) {
    const tile = button.closest(".thumb");
    action(tileMedia(tile), tile);
}

// One gallery tile. Built with DOM calls and closures, so a file name holding
// quotes or markup is only ever data (never parsed as HTML or JavaScript).
function buildThumb(media, options = {}) {
    const stack = media.stack || [];
    const thumb = document.createElement("div");
    thumb.className = "thumb";
    thumb.dataset.id = media.id;
    thumb.dataset.name = media.name;
    thumb.dataset.video = media.video;
    thumb.dataset.stack = JSON.stringify(stack);
    thumb.dataset.options = JSON.stringify(options);
    thumb.onclick = () => openMedia(media.id, media.video, options);

    const img = document.createElement("img");
    img.loading = "lazy";
    img.alt = media.video ? "video" : "media";
    img.src = previewUrl(media);
    if (media.video) img.onerror = () => { img.onerror = null; img.src = "/static/placeholder.svg"; };
    thumb.appendChild(img);
    if (media.video) {
        const badge = document.createElement("div");
        badge.className = "video-badge";
        badge.appendChild(materialIcon("play_circle", "16px"));
        thumb.appendChild(badge);
    }
    if (stack.length) {
        const badge = document.createElement("div");
        badge.className = "stack-badge";
        badge.title = `${stack.length + 1} photos stacked`;
        badge.append(materialIcon("stacks", "16px"), String(stack.length + 1));
        thumb.appendChild(badge);
    }
    const overlay = document.createElement("div");
    overlay.className = "thumb-overlay";
    thumb.appendChild(overlay);

    const optionsBtn = document.createElement("button");
    optionsBtn.className = "options-btn-mini";
    optionsBtn.appendChild(materialIcon("more_vert", "18px"));
    optionsBtn.onclick = (event) => { event.stopPropagation(); toggleDropdown(optionsBtn); };
    thumb.appendChild(optionsBtn);

    const dropdown = document.createElement("div");
    dropdown.className = "dropdown hidden";
    dropdown.onclick = (event) => event.stopPropagation();
    fillMenu(dropdown, media, thumb);
    thumb.appendChild(dropdown);
    return thumb;
}

// More photos at the end of a page, under their dates. `optionsOf` gives the
// options for the tiles of a group, and `kept` a tile that is there already.
function appendGroups(container, groups, optionsOf = () => ({}), kept = () => null) {
    groups.forEach(group => {
        const last = container.querySelector(".date-group:last-of-type");
        let gallery;
        if (last && last.querySelector(".date-label").textContent.trim() === group.date) {
            gallery = last.querySelector(".gallery");
            last.classList.remove("hidden");
        } else {
            const box = document.createElement("div"), label = document.createElement("div");
            gallery = document.createElement("div");
            [box.className, label.className, gallery.className] = ["date-group", "date-label", "gallery"];
            label.textContent = group.date; // can be the name of an album
            box.append(label, gallery);
            container.appendChild(box);
        }
        gallery.append(...group.tiles.map(tile => kept(tile) || buildThumb(tile, tile.options || optionsOf(group))));
    });
}

function materialIcon(name, size) {
    const icon = document.createElement("span");
    icon.className = "material-symbols-outlined";
    icon.style.fontSize = size;
    icon.textContent = name;
    return icon;
}

    const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/updates`);
    socket.onmessage = (event) => {
        const data = JSON.parse(event.data);
        if (data.type === "new_media") {
            if (location.pathname !== "/") return; // it may not belong on this page
            const galleryContainer = document.querySelector(".gallery-container");
            if (!galleryContainer) return;

            // Find the first date group to prepend to
            let firstGroup = galleryContainer.querySelector(".date-group");
            let gallery;

            if (!firstGroup) {
                // Create new group if none exist
                const groupDiv = document.createElement('div');
                groupDiv.className = 'date-group';
                groupDiv.innerHTML = `<div class="date-label">New</div><div class="gallery"></div>`;
                galleryContainer.prepend(groupDiv);
                gallery = groupDiv.querySelector('.gallery');
            } else {
                gallery = firstGroup.querySelector('.gallery');
                firstGroup.classList.remove("hidden");
            }
            
            gallery.prepend(buildThumb(data));
    }
};

async function renamePerson(name) {
    const newName = await customPrompt(`Rename ${name} to:`);
    if (!newName || newName === name) return;
    // Not a form submit, which would show a refusal as a page of raw JSON.
    const res = await fetch("/rename_person", {
        method: "POST",
        body: new URLSearchParams({ original: name, new_name: newName })
    });
    if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        return customAlert(data.error || "The person could not be renamed.", "Error");
    }
    window.location.href = `/people/${encodeURIComponent(newName.trim())}`;
}

// Hide a person from the People page, or show them there again. The answer says
// for whom they are hidden now: "everyone", "me" or "no".
async function hidePerson(button, name, forEveryone) {
    const data = await postJson("/hide_person", { name, for_everyone: forEveryone });
    if (!data) return;
    button.closest(".hide-person").dataset.hidden = data.hidden;
    showToast(hiddenMessage(forEveryone), { label: "Undo", action: () => restorePerson(button, name) });
}

async function restorePerson(button, name) {
    const place = button.closest(".hide-person");
    const data = await postJson("/restore_person", { name, for_everyone: place.dataset.hidden === "everyone" });
    if (!data) return;
    place.dataset.hidden = data.hidden;
    showToast(data.hidden === "me" ? "Restored for everyone else. You hid them for yourself too."
        : `${name} is on the People page again.`);
}

// A Restore button on the Hidden screen.
async function restoreHidden(button, url, body) {
    const data = await postJson(url, body);
    if (!data) return;
    if (data.problems?.length) return showProblems(data.problems, "Not restored");
    const section = button.closest(".hidden-section");
    button.closest(".hidden-tile").remove();
    if (!section.querySelector(".hidden-tile")) return location.reload();
    showToast("Restored.");
}

async function removePerson(name) {
    const sure = await customConfirm(
        `Use this when "${name}" is not a person, such as a tire mistaken for a face. The group and all of its `
        + "boxes are removed. Your photos, and other people in them, stay. If the group also "
        + "holds a real face, that face is removed too, so remove the wrong ones from their photos one at a time "
        + "instead. This cannot be undone.", "Not a Face");
    if (!sure) return;
    try {
        const res = await fetch("/not_a_person", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name })
        });
        const data = await res.json();
        if (data.error) return customAlert(data.error, "Error");
        await customAlert(data.message);
        window.location.href = "/people";
    } catch (e) {
        console.error(e);
        customAlert("Failed to remove this group.", "Error");
    }
}

function showPersonDetails(name) {
    fetch(`/person_details/${encodeURIComponent(name)}`)
      .then(res => res.json())
      .then(data => {
        if (data.error) return customAlert(data.error, "Error");
  
        const container = document.getElementById("person-content");
        container.innerHTML = ""; // Clear previous content

        container.style.flexDirection = "column";
        container.style.alignItems = "flex-center";
  
        // Title
        const title = document.createElement("h2");
        title.textContent = name;
        title.style.marginBottom = "1rem";
        title.style.fontSize = "1.1rem";
        container.appendChild(title);
  
        // Section container
        const section = document.createElement("div");
        section.className = "meta-section";
  
        const formatBytes = bytes =>
          bytes > 0 ? `${(bytes / 1024 / 1024).toFixed(2)} MB` : "N/A";
  
        const info = [
          { label: "Total Media", value: data.total },
          { label: "Images", value: data.images },
          { label: "Videos", value: data.videos },
          { label: "Size Range", value: `${formatBytes(data.min_size)} – ${formatBytes(data.max_size)}` },
          { label: "First Seen", value: data.first_seen ? new Date(data.first_seen * 1000).toLocaleString() : "N/A" },
          { label: "Last Seen", value: data.last_seen ? new Date(data.last_seen * 1000).toLocaleString() : "N/A" },
          { label: "Common Objects", value: data.objects, isList: true }
        ];
  
        info.forEach(item => {
          const row = document.createElement("div");
          row.className = "meta-item";
  
          const label = document.createElement("span");
          label.textContent = item.label;
  
          const val = document.createElement("span");

          if (item.isList && Array.isArray(item.value) && item.value.length > 0) {
            const list = document.createElement("ul");
            list.style.margin = 0;
            list.style.paddingLeft = "1.2rem";
            list.style.textAlign = "left";
    
            item.value.forEach(obj => {
                const li = document.createElement("li");
                li.textContent = obj;
                list.appendChild(li);
            });
    
            val.style.display = "block";
            val.appendChild(list);
          } else {
            val.textContent = Array.isArray(item.value) ? (item.value.join(", ") || "None") : item.value;
          }
  
          row.appendChild(label);
          row.appendChild(val);
          section.appendChild(row);
        });
  
        const sectionWrapper = document.createElement("div");
        sectionWrapper.className = "meta-section";
        sectionWrapper.appendChild(section);

        container.appendChild(title);
        container.appendChild(sectionWrapper);
  
        // Show modal
        document.getElementById("person-modal").style.display = "flex";
      });
}

function closePersonModal() {
document.getElementById("person-modal").style.display = "none";
}

function exportPerson(name) {
    window.location.href = `/export_person/${encodeURIComponent(name)}`;
}

function createAlbum(name) {
    fetch("/create_album_from_person", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name })
    }).then(res => res.json()).then(data =>
        data.error ? customAlert(data.error, "Error") : customAlert(data.message || "Album created."));
}

async function mergePerson(current) {
    const mergeWith = await customPrompt(`Merge ${current} with who?`);
    if (!mergeWith || mergeWith === current) return;
    
    const rename = await customPrompt("Optional: rename merged identity (leave blank to keep current)", current);
    
    fetch("/merge_people", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
            source: mergeWith,
            target: current,
            rename: rename || current
        })
    }).then(res => res.json()).then(async data => {
      if (data.error) return customAlert(data.error, "Error");
      await customAlert((data.message || "Merged successfully.") + (data.warning ? " " + data.warning : ""));
      location.reload();
    });
}

async function renameAlbum(id, currentName) {
    const newName = await customPrompt(`Rename album "${currentName}" to:`, currentName);
    if (!newName || newName === currentName) return;
    fetch("/rename_album", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id, new_name: newName })
    }).then(res => res.json()).then(async data => {
      await customAlert(data.message || "Renamed");
      location.reload();
    });
}

async function deleteAlbum(id, name) {
    if (!(await customConfirm(`Are you sure you want to delete album "${name}"?`))) return;
    fetch(`/delete_album/${id}`, { method: "DELETE" })
    .then(res => res.json())
    .then(async data => {
        await customAlert(data.message || "Deleted");
        location.reload();
    });
}

async function mergeAlbum(targetName) {
    const mergeName = await customPrompt(`Merge album "${targetName}" with:`);
    if (!mergeName || mergeName === targetName) return;
    fetch("/merge_albums", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: mergeName, target: targetName })
    }).then(res => res.json()).then(async data => {
        await customAlert(data.message || "Merged");
        location.reload();
    });
}

async function combineAlbums(name1) {
    const name2 = await customPrompt(`Combine "${name1}" with:`);
    if (!name2) return;
    const combined = await customPrompt("Name of the new combined album:");
    if (!combined) return;
    fetch("/combine_albums", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ album1: name1, album2: name2, new_name: combined })
    }).then(res => res.json()).then(async data => {
        await customAlert(data.message || "Combined");
        location.reload();
    });
}

// Global click listener
document.addEventListener("click", e => {
    if (isMobile()) return; // touch.js does it there
    const clickedDropdown = e.target.closest(".dropdown");
    const clickedButton = e.target.closest(".options-btn, .options-btn-mini, .icon-btn");
  
    if (!clickedDropdown && !clickedButton) closeDropdowns();
}, true); // before an opened photo keeps the click to itself