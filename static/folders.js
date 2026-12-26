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
    return `${item.photos.toLocaleString()} ${item.photos === 1 ? "item" : "items"}`;
}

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

function buildRow({ item, folder, depth }) {
    const row = element("li", "folder-row");
    row.style.setProperty("--depth", depth);
    row.classList.toggle("selected", item.address === selected);

    const line = element("div", "folder-line");
    line.addEventListener("click", event => {
        if (!event.target.closest("button, input")) select(item.address);
    });

    const open = element("button", "folder-open");
    open.type = "button";
    open.dataset.key = `open ${item.address}`;
    if (item.has_subfolders) {
        const isOpen = opened.has(item.address);
        open.setAttribute("aria-expanded", isOpen);
        open.setAttribute("aria-label", `Subfolders of ${item.name}`);
        const icon = element("span", "material-symbols-outlined", isOpen ? "expand_more" : "chevron_right");
        icon.setAttribute("aria-hidden", "true");
        open.append(icon);
        open.addEventListener("click", () => toggleSubfolders(item));
    } else {
        open.style.visibility = "hidden";
    }

    const box = element("input");
    box.type = "checkbox";
    box.dataset.key = `box ${item.address}`;
    box.checked = item.included;
    box.indeterminate = item.mixed;
    box.setAttribute("aria-label", `Include ${item.name}`);
    box.addEventListener("change", () => choose(item));

    const name = element("button", "folder-name", item.name);
    name.type = "button";
    name.title = item.address;
    name.dataset.key = `name ${item.address}`;
    name.setAttribute("aria-pressed", item.address === selected);
    name.addEventListener("click", () => select(item.address));

    line.append(open, box, name, element("span", "folder-count", countText(item)));
    if (item === folder) line.append(element("span", "folder-status", statusText(folder)));
    row.append(line);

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

function render() {
    const rows = visibleRows();
    if (!rows.some(({ item }) => item.address === selected)) selected = null;
    const focused = document.activeElement && document.activeElement.dataset.key;
    folderList.replaceChildren(...rows.map(buildRow));
    if (focused) {
        const again = [...folderList.querySelectorAll("[data-key]")].find(one => one.dataset.key === focused);
        if (again) again.focus();
    }
    document.getElementById("no-folders").hidden = rows.length > 0;
    document.getElementById("uploads-to").textContent = `New uploads go to ${overview.uploads_to}`;

    const chosen = chosenRow();
    actionButtons.forEach(button => {
        button.disabled = !chosen || (button.dataset.action !== "rescan" && chosen.item !== chosen.folder);
    });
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

async function add(address) {
    const added = await postJson("/api/folders", { address });
    if (!added) return;
    selected = added.address;
    showToast(added.ticked ? "This folder is part of one on the list, and is included there." : "SortaPix is looking for photos in it now.");
    await refresh(true);
}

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
    const address = await askForFolder("Add Folder", "Add");
    if (address !== null) await add(address);
}

// Change location: compare first, and change only after a look at the result.
const movePanel = document.getElementById("move-folder");
const moveText = document.getElementById("move-text");
const moveUse = document.getElementById("move-use");
let moving = null;  // the folder that is being compared

const inWords = (number, one, many) => `${number.toLocaleString()} ${number === 1 ? one : many}`;

function stopMoving() {
    moving = null;
    movePanel.hidden = true;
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

moveUse.addEventListener("click", () => busy(moveUse, async () => {
    if (!moving || !(await postJson(`/api/folders/${moving.folder.id}/move`, {}))) return;
    stopMoving();
    showToast("The folder has its new location.");
    await refresh(true);
}));
document.getElementById("move-cancel").addEventListener("click", stopMoving);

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
