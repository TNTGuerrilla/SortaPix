// static/stack.js: the photos that are folded into one tile, below the photo
// that is open, and what can be done with them.

// The members of the current tile's stack, or null.
function currentStack() {
    const tile = currentGallery.tiles[currentGallery.currentIndex];
    return tile && tile.stack.length ? [tile, ...tile.stack] : null;
}

function renderStackStrip(container, shown) {
    container.querySelector(".stack-strip")?.remove();
    const folded = currentStack(), tile = openTile();
    if (!folded) return;
    // At the bottom the strip would cover a video's own controls.
    const strip = makeElement("div", "stack-strip" + (shown.video ? " over-video" : ""));
    strip.addEventListener("click", e => e.stopPropagation());
    const items = makeElement("div", "stack-strip-items");
    const addItem = (media, dimmed) => {
        const picture = document.createElement("img");
        picture.alt = "";
        picture.src = previewUrl(media);
        const button = makeElement("button", "stack-strip-item" + (dimmed ? " dimmed" : ""), picture);
        button.type = "button";
        button.title = media.name;
        button.setAttribute("aria-label", media.name);
        button.onclick = () => renderModalContent(media, currentGallery.options);
        if (media.id === shown.id) {
            button.classList.add("current");
            button.setAttribute("aria-current", "true");
        }
        items.append(button);
    };
    folded.forEach(media => addItem(media, false));

    // A search can show a part of a stack only.
    const members = fetch(`/api/stack?id=${folded[0].id}`).then(res => res.json()).then(data => data.members || []);
    const showAll = makeElement("button", "stack-strip-button", "");
    showAll.type = "button";
    showAll.hidden = true;
    members.then(all => {
        const known = new Set(folded.map(media => media.id));
        const others = all.filter(media => !known.has(media.id));
        if (!others.length) return;
        showAll.textContent = `Show all ${all.length}`;
        showAll.hidden = false;
        showAll.onclick = () => {
            others.forEach(media => addItem(media, true));
            showAll.remove();
        };
    }).catch(e => console.error(e));

    const more = makeElement("button", "stack-strip-button options-btn", materialIcon("more_vert", "20px"));
    more.type = "button";
    more.setAttribute("aria-label", "More for this stack");
    more.onclick = () => toggleDropdown(more);
    const menu = makeElement("div", "dropdown hidden");
    const choice = (label, action) => {
        const button = makeElement("button", "", label);
        button.type = "button";
        button.onclick = action;
        menu.append(button);
    };
    choice("Remove from stack", () => changeStack("/api/stacks/remove", shown,
        "Take this photo out of its stack? It will not be stacked with these photos again unless you stack them yourself."));
    choice("Unstack all", () => changeStack("/api/stacks/unstack", shown,
        "Separate every photo in this stack? They will not be stacked together again unless you stack them yourself."));
    choice("Keep this, hide the rest", () => keepOnly(shown, members, tile, false));
    if (CAN_DELETE) choice("Keep this, delete the rest", () => keepOnly(shown, members, tile, true));

    strip.append(items, showAll, more, menu);
    container.append(strip);
    items.querySelector(".current")?.scrollIntoView({ block: "nearest", inline: "center" });
}

async function changeStack(url, media, question) {
    if (!(await customConfirm(question, "Stacks"))) return;
    if (await postJson(url, { media_id: media.id })) window.location.reload();
}

// Hide or delete all photos of the stack but this one.
async function keepOnly(media, members, tile, deletes) {
    let rest;
    try {
        rest = (await members).filter(one => one.id !== media.id).map(one => one.id);
    } catch (e) {
        console.error(e);
        return customAlert("SortaPix could not be reached.", "Error");
    }
    if (!rest.length || (deletes && !(await sureToDelete(rest.length)))) return;
    const data = await postJson(deletes ? "/delete" : "/hide", { ids: rest });
    if (!data) return;
    const gone = deletes ? data.done : rest;
    if (gone.length) {
        const putBack = leaveStack(media, tile, gone);
        const others = gone.length === 1 ? "1 other photo" : `${gone.length} other photos`;
        showToast(deletes ? `${others} deleted.` : `${others} hidden${SIGNED_IN ? " for you" : " for everyone"}.`, {
            label: "Undo",
            action: async () => {
                const undone = await postJson(deletes ? "/undelete" : "/restore", { ids: gone });
                if (!undone) return;
                if (undone.problems?.length) {
                    await showProblems(undone.problems, "Not restored");
                    return location.reload();
                }
                putBack();
            }
        });
    }
    if (deletes) showProblems(data.problems, "Not deleted");
}

// These left the stack of this tile, which shows `media` from now on. What
// stays is folded below it. Returns a function that puts them back.
function leaveStack(media, tile, gone) {
    if (!tile?.isConnected) return () => {};
    const top = tileMedia(tile);
    const left = [top, ...top.stack].filter(one => one.id !== media.id && !gone.includes(one.id));
    const instead = buildThumb({ ...media, stack: left }, JSON.parse(tile.dataset.options || "{}"));
    const swap = (from, to) => {
        from.replaceWith(to);
        window.dispatchEvent(new CustomEvent("tiles-changed", { detail: 0 }));
        if (!currentGallery.shown) return;
        refreshTiles();
        renderStackStrip(document.getElementById("media-view"), currentGallery.shown);
    };
    swap(tile, instead);
    return () => swap(instead, tile);
}
