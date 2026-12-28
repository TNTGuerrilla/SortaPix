// static/folders.js: the Folders page

const folderList = document.getElementById("folder-list");
const actionButtons = [...document.querySelectorAll(".folder-actions button")];

let overview = { folders: [], uploads_to: "" };
let known = "";             // the overview as it arrived, to notice changes
let latest = 0;             // so that a late answer does not replace a newer one
let selected = null;        // the address of the chosen row
let timer = null;
const opened = new Map();   // address of an open folder: its subfolders

function element(tag, className, text) {
    const made = document.createElement(tag);
    if (className) made.className = className;
    if (text !== undefined) made.textContent = text;
    return made;
}

// Every row that is visible now, from top to bottom.
function visibleRows() {
    const rows = [];
    const visit = (item, folder, depth) => {
        rows.push({ item, folder, depth });
        (opened.get(item.address) || []).forEach(inside => visit(inside, folder, depth + 1));
    };
    overview.folders.forEach(folder => visit(folder, folder, 0));
    return rows;
}

function countText(item) {
    if (!item.included && !item.mixed) return "not included";
    // What the scan still has to add belongs to it already.
    const all = item.photos + item.waiting, size = item.size + item.waiting_size;
    return item.waiting ? `${item.photos.toLocaleString()} of ${amountInWords(all, size)}` : amountInWords(all, size);
}

// For a folder that has some in it, and more in its subfolders.
const directText = (direct, all) => direct && direct < all ? `${direct.toLocaleString()} of them directly in this folder` : "";

function statusText(folder) {
    if (folder.scanning) return "being scanned";
    if (folder.state === "away") return "not connected";
    if (folder.state === "empty") return "suddenly empty";
    if (!folder.scanned) return "not scanned yet";
    const date = new Date(folder.scanned * 1000);
    const today = date.toDateString() === new Date().toDateString();
    return `scanned ${today ? date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : date.toLocaleDateString()}`;
}

function notes(folder) {
    const found = [];
    if (folder.uploads) {
        found.push(folder.uploads === folder.address ? "New uploads go here." : `New uploads go to ${folder.uploads}`);
    }
    if (folder.state === "away") {
        found.push("Its photos stay in the library, and can be opened again once it is connected. If the folder was moved, use Change location.");
    }
    if (folder.only_online) {
        found.push(`${folder.only_online === 1 ? "1 photo is" : `${folder.only_online.toLocaleString()} photos are`} only in the cloud, so SortaPix left ${folder.only_online === 1 ? "it" : "them"} out. To add ${folder.only_online === 1 ? "it" : "them"}, open this folder on the computer, choose "Always keep on this device" there, and then Rescan here.`);
    }
    if (folder.network) {
        found.push("This folder is on another computer. Keep that computer on, or its photos cannot be opened.");
    }
    return found;
}

function countOf(text, below) {
    const count = element("span", "folder-count", text);
    if (below) count.append(element("small", "", below));
    return count;
}

// A row with its arrow, checkbox and name. `on` has what they do.
function buildLine(item, depth, isOpen, on) {
    const row = element("li", "folder-row");
    row.style.setProperty("--depth", depth);

    const line = element("div", "folder-line");
    line.addEventListener("click", event => {
        if (!event.target.closest("button, input")) on.name();
    });

    const open = element("button", "folder-open");
    open.type = "button";
    open.dataset.key = `open ${item.address}`;
    if (item.has_subfolders) {
        open.setAttribute("aria-expanded", isOpen);
        open.setAttribute("aria-label", `Subfolders of ${item.name}`);
        const icon = element("span", "material-symbols-outlined", isOpen ? "expand_more" : "chevron_right");
        icon.setAttribute("aria-hidden", "true");
        open.append(icon);
        open.addEventListener("click", on.open);
    } else {
        open.style.visibility = "hidden";
    }

    const box = element("input");
    box.type = "checkbox";
    box.dataset.key = `box ${item.address}`;
    box.checked = item.included;
    box.indeterminate = item.mixed;
    box.setAttribute("aria-label", `Include ${item.name}`);
    box.addEventListener("change", on.tick);

    const name = element("button", "folder-name", item.name);
    name.type = "button";
    name.title = item.address;
    name.dataset.key = `name ${item.address}`;
    name.addEventListener("click", on.name);

    line.append(open, box, name);
    row.append(line);
    return { row, line, name };
}

function buildRow({ item, folder, depth }) {
    const { row, line, name } = buildLine(item, depth, opened.has(item.address), {
        open: () => toggleSubfolders(item), tick: () => choose(item), name: () => select(item.address)
    });
    row.classList.toggle("selected", item.address === selected);
    name.setAttribute("aria-pressed", item.address === selected);
    line.append(countOf(countText(item), item.waiting ? "" : directText(item.direct, item.photos)));
    if (item === folder) line.append(element("span", "folder-status", statusText(folder)));

    if (item === folder) {
        notes(folder).forEach(text => row.append(element("p", "folder-note", text)));
        if (folder.state === "empty") {
            const note = element("p", "folder-note", "All of its photos are suddenly gone, so nothing was changed. The drive may not be connected. ");
            const accept = element("button", "folders-button", "This folder is empty on purpose");
            accept.type = "button";
            accept.dataset.key = `empty ${item.address}`;
            accept.addEventListener("click", () => act(folder, "empty"));
            note.append(accept);
            row.append(note);
        }
    }
    if (opened.has(item.address) && !opened.get(item.address).length) {
        row.append(element("p", "folder-note", "It has no subfolders."));
    }
    return row;
}

// Resolves once no button or key is held down. Rows that are replaced between
// pressing and letting go would lose the click.
let held = false, onRelease = [];
const release = () => setTimeout(() => {
    held = false;
    onRelease.splice(0).forEach(go => go());
});
["pointerdown", "keydown"].forEach(type => document.addEventListener(type, () => { held = true; }, true));
["pointerup", "pointercancel", "keyup"].forEach(type => document.addEventListener(type, release, true));
window.addEventListener("blur", release);
const released = () => held ? new Promise(go => onRelease.push(go)) : Promise.resolve();

// Replace the rows of a list, and leave the keyboard where it was.
function fill(list, rows) {
    const focused = list.contains(document.activeElement) && document.activeElement.dataset.key;
    list.replaceChildren(...rows);
    if (focused) {
        const again = [...list.querySelectorAll("[data-key]")].find(one => one.dataset.key === focused);
        if (again) again.focus();
    }
}

function render() {
    const rows = visibleRows();
    if (!rows.some(({ item }) => item.address === selected)) selected = null;
    fill(folderList, rows.map(buildRow));
    document.getElementById("no-folders").hidden = rows.length > 0;
    const uploadsTo = document.getElementById("uploads-to");
    if (uploadsTo) uploadsTo.textContent = `New uploads go to ${overview.uploads_to}`;
    showSetUp(rows.length > 0);

    const chosen = chosenRow();
    actionButtons.forEach(button => {
        button.disabled = !chosen || (button.dataset.action !== "rescan" && chosen.item !== chosen.folder);
    });
}

// On the first start this list is one step of the setup.
function showSetUp(hasFolders) {
    const next = document.getElementById("setup-next");
    if (!next) return;
    next.disabled = !hasFolders;
    addButton.classList.toggle("primary", !hasFolders);
    document.getElementById("setup-empty").hidden = hasFolders;
    document.getElementById("no-folders").hidden = true;
}

function chosenRow() {
    return visibleRows().find(({ item }) => item.address === selected);
}

function select(address) {
    selected = address;
    render();
}

// Null after showing what went wrong.
async function loadSubfolders(address) {
    const data = await postJson("/api/folders/subfolders", { path: address });
    return data && data.subfolders;
}

async function toggleSubfolders(item) {
    if (opened.has(item.address)) {
        opened.delete(item.address);
    } else {
        const found = await loadSubfolders(item.address);
        if (!found) return;
        opened.set(item.address, found);
    }
    render();
}

// Load the list again. The open folders are only asked again if something in
// it is different, or `all` is set.
async function refresh(all = false) {
    clearTimeout(timer);
    const mine = ++latest;
    try {
        const res = await fetch("/api/folders");
        if (!res.ok) throw new Error(`status ${res.status}`);
        const text = await res.text();
        if (mine !== latest) return;
        if (all || text !== known) {
            overview = JSON.parse(text);
            const visible = new Set(visibleRows().map(({ item }) => item.address));
            for (const address of [...opened.keys()]) {
                const res = visible.has(address) && await fetch("/api/folders/subfolders", {
                    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: address })
                });
                if (mine !== latest) return;
                if (!opened.has(address)) continue;  // closed meanwhile
                if (res && res.ok) opened.set(address, (await res.json()).subfolders);
                else opened.delete(address);
            }
            await released();
            if (mine !== latest) return;
            known = text;
            render();
        }
    } catch (error) {
        console.error("Folders could not be loaded:", error);
    }
    if (mine === latest) {
        timer = setTimeout(() => refresh(), overview.folders.some(folder => folder.scanning) ? 3000 : 30000);
    }
}

async function choose(item) {
    const included = item.mixed || !item.included;
    // The box shows what is stored, not what was clicked.
    render();
    if (item.mixed && !(await customConfirm("Include everything in this folder? What you chose for its subfolders is forgotten.", "Folders"))) return;
    if (!(await postJson("/api/folders/choose", { path: item.address, included }))) return;
    if (!included && item.photos) showToast("Its photos are hidden now. Tick the folder again to bring them back.");
    await refresh(true);
}

async function add(address, choices = []) {
    const added = await postJson("/api/folders", { address, choices });
    if (!added) return false;
    selected = added.address;
    showToast(added.ticked ? "This folder is part of one on the list, and is included there." : "SortaPix is looking for photos in it now.");
    await refresh(true);
    return true;
}

// A new folder: show what is in it first, and add it only when told to.
const newPanel = document.getElementById("new-folder");
const newList = document.getElementById("new-folder-list");
const newAdd = document.getElementById("new-folder-add");
const newTotal = document.getElementById("new-folder-total");
let adding = null;  // { top, choices, counts, chosen }: the folder with its subfolders, what was clicked, in that order, and what is counted
let countTimer = null;

function lookInto(address, path = null) {
    return postJson("/api/folders/look", { address, path });
}

function isMixed(item) {
    return item.inside ? item.inside.some(one => one.included !== item.included || isMixed(one)) : item.mixed;
}

function setAll(item, included) {
    Object.assign(item, { included, mixed: false, decided: true });
    (item.inside || []).forEach(one => setAll(one, included));
}

// Every row of the new folder that is visible now.
function visibleNew(item = adding.top) {
    return [item, ...(item.open ? item.inside.flatMap(visibleNew) : [])];
}

// Ask how much is in what is visible, until all of it is counted. The numbers
// come from the lists of files, while the folder is looked through.
async function countNew() {
    clearTimeout(countTimer);
    const mine = adding;
    if (!mine) return;
    const asked = mine.asked = {};
    let found = null;
    try {
        const res = await fetch("/api/folders/count", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ address: mine.top.address, paths: visibleNew().map(item => item.address), choices: mine.choices })
        });
        if (res.ok) found = await res.json();
    } catch (error) {
        console.error("The folder could not be counted:", error);
    }
    await released();
    // Something was clicked meanwhile, which has asked again.
    if (adding !== mine || mine.asked !== asked) return;
    if (found) {
        mine.counts = { ...mine.counts, ...found.folders };
        mine.chosen = found.chosen;
        renderNew();
    }
    const all = found && Object.values(found.folders).every(one => one.counted) && (!found.chosen || found.chosen.counted);
    if (!all) countTimer = setTimeout(countNew, found ? 700 : 5000);
}

function newCount(item) {
    const count = adding.counts[item.address];
    if (!count) return countOf("", "");
    const online = count.only_online ? `${itemsInWords(count.only_online)} only in the cloud` : "";
    if (!count.counted) return countOf(count.items ? `${amountInWords(count.items, count.size)} so far` : "counting", "");
    return countOf(amountInWords(count.items, count.size), online || directText(count.direct, count.items));
}

function renderNew() {
    const rows = [];
    const visit = (item, depth) => {
        const { row, line } = buildLine({ ...item, mixed: isMixed(item) }, depth, Boolean(item.open), {
            open: () => openNew(item), tick: () => tickNew(item), name: () => tickNew(item)
        });
        line.append(newCount(item));
        if (item.open && !item.inside.length) row.append(element("p", "folder-note", "It has no subfolders."));
        rows.push(row);
        if (item.open) item.inside.forEach(one => visit(one, depth + 1));
    };
    visit(adding.top, 0);
    fill(newList, rows);
    newAdd.disabled = !adding.top.included && !isMixed(adding.top);
    const { chosen } = adding;
    newTotal.hidden = !chosen || !chosen.items && !chosen.counted;
    if (chosen) newTotal.textContent = `Will be added: ${amountInWords(chosen.items, chosen.size)}${chosen.counted ? "" : " so far"}`;
}

function tickNew(item) {
    const included = isMixed(item) || !item.included;
    setAll(item, included);
    adding.choices.push({ path: item.address, included });
    renderNew();
    countNew();
}

async function openNew(item) {
    const mine = adding;
    if (!item.inside) {
        const found = await lookInto(mine.top.address, item.address);
        if (!found || adding !== mine || item.inside) return;
        item.inside = found.subfolders;
        // What was clicked here counts for everything in it.
        if (item.decided) item.inside.forEach(one => setAll(one, item.included));
    }
    item.open = !item.open;
    renderNew();
    countNew();
}

async function confirmFolder(address) {
    const found = await lookInto(address);
    if (!found) return;
    if (found.part_of === found.address) {
        stopAdding();
        select(found.address);
        showToast("This folder is on the list already.");
        return;
    }
    adding = { choices: [], counts: {}, chosen: null, top: {
        address: found.address, name: found.address, included: found.included, mixed: found.mixed,
        has_subfolders: found.subfolders.length > 0, open: found.subfolders.length > 0, inside: found.subfolders
    } };
    document.getElementById("new-folder-text").textContent = found.subfolders.length
        ? "Untick the subfolders you do not want. Nothing is added before you press Add, and you can change the checkboxes later."
        : "It has no subfolders. Nothing is added before you press Add.";
    const part = document.getElementById("new-folder-part");
    part.hidden = !found.part_of;
    part.textContent = `This folder is part of ${found.part_of}, which is on the list. It will be included there.`;
    newPanel.hidden = false;
    renderNew();
    countNew();
    newPanel.scrollIntoView({ block: "nearest" });
    document.getElementById("new-folder-title").focus();
}

function stopAdding() {
    clearTimeout(countTimer);
    adding = null;
    newPanel.hidden = true;
}

newAdd.addEventListener("click", () => busy(newAdd, async () => {
    const mine = adding;
    if (!mine) return;
    // From now on the scan counts, so an answer that is on its way is not wanted.
    clearTimeout(countTimer);
    mine.asked = null;
    if (await add(mine.top.address, mine.choices)) {
        if (adding === mine) stopAdding();
    } else countNew();
}));
document.getElementById("new-folder-cancel").addEventListener("click", () => {
    stopAdding();
    addButton.focus();
});

// Let someone pick or type a folder. Null when they cancel.
async function askForFolder(title, confirmText, current = "") {
    const refusal = document.getElementById("add-folder").dataset.refusal;
    if (refusal) {
        await customAlert(refusal, title);
        return null;
    }
    if (ON_HOST) {
        const picked = await postJson("/api/folders/browse", {});
        if (!picked || picked.path === "") return null;
        if (picked.path !== null) return picked.path;
    }
    const address = await customPrompt("Type the address of the folder, as the computer that runs SortaPix knows it. Examples: D:\\Photos, \\\\NAS\\Photos or /mnt/photos", current, title, { confirmText });
    return address && address.trim() ? address : null;
}

async function addFolder() {
    const address = await askForFolder("Add Folder", "Next");
    if (address !== null) await confirmFolder(address);
}

// Change location: compare first, and change only after a look at the result.
const movePanel = document.getElementById("move-folder");
const moveText = document.getElementById("move-text");
const moveUse = document.getElementById("move-use");
let moving = null;  // the folder that is being compared

const inWords = (number, one, many) => `${number.toLocaleString()} ${number === 1 ? one : many}`;

function stopMoving() {
    moving = null;
    if (movePanel) movePanel.hidden = true; // the setup has none
}

async function changeLocation(folder) {
    const address = await askForFolder("Change location", "Compare", folder.address);
    if (address === null || !(await postJson(`/api/folders/${folder.id}/compare`, { address }))) return;
    const mine = moving = { folder };
    moveUse.hidden = true;
    movePanel.hidden = false;
    moveText.textContent = "Looking through the new folder.";
    while (moving === mine) {
        let now;
        try {
            const res = await fetch(`/api/folders/${folder.id}/compare`);
            now = await res.json();
            if (!res.ok) now = { error: now.error };
        } catch (error) {
            now = { working: true };  // try again
        }
        if (moving !== mine) return;
        if (now.error) {
            moveText.textContent = now.error;
            return;
        }
        if (!now.working) {
            const all = now.recognized + now.not_found;
            moveText.textContent = `${now.recognized.toLocaleString()} of ${inWords(all, "photo", "photos")} recognized, ${now.not_found.toLocaleString()} not found, ${now.new.toLocaleString()} new.`
                + (now.not_found ? " Those not found are listed on the Hidden page until they turn up." : "");
            moveUse.hidden = false;
            return;
        }
        if (now.checked) moveText.textContent = `Compared ${inWords(now.checked, "file", "files")} so far.`;
        await new Promise(resolve => setTimeout(resolve, 1000));
    }
}

moveUse?.addEventListener("click", () => busy(moveUse, async () => {
    if (!moving || !(await postJson(`/api/folders/${moving.folder.id}/move`, {}))) return;
    stopMoving();
    showToast("The folder has its new location.");
    await refresh(true);
}));
document.getElementById("move-cancel")?.addEventListener("click", stopMoving);

async function act(folder, action, body = {}) {
    const done = await postJson(`/api/folders/${folder.id}/${action}`, body);
    if (done) await refresh(true);
    return done;
}

const actions = {
    rescan: ({ item, folder }) => act(folder, "rescan", item === folder ? {} : { path: item.address }),
    move: ({ folder }) => changeLocation(folder),
    uploads: ({ folder }) => act(folder, "uploads"),
    async remove({ folder }) {
        if (!(await customConfirm("Take this folder off the list? Its photos are hidden, not deleted, and come back if you add it again.", "Remove"))) return;
        if (await act(folder, "remove")) {
            showToast("The folder is off the list.", { label: "Undo", action: () => add(folder.address) });
        }
    }
};

// One thing at a time: a second click while a folder window is open, or a slow
// computer answers, would only do the same again.
async function busy(button, action) {
    if (button.getAttribute("aria-busy")) return;
    button.setAttribute("aria-busy", "true");
    try {
        await action();
    } finally {
        button.removeAttribute("aria-busy");
    }
}

actionButtons.forEach(button => button.addEventListener("click", () => busy(button, async () => {
    const chosen = chosenRow();
    if (chosen) await actions[button.dataset.action](chosen);
})));
const addButton = document.getElementById("add-folder");
addButton.addEventListener("click", () => busy(addButton, addFolder));
document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(timer);
    else refresh();
});
refresh();
