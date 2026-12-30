// static/progress.js: what is in the library, and how far a scan is. A button
// on every page says it in short, and opens a list with each folder.
(function () {
    const ASK_AGAIN_MS = 2000, ASK_IDLE_MS = 30000;
    const buttons = [...document.querySelectorAll("[data-status]")];
    const strip = document.getElementById("status-strip");
    const panel = document.getElementById("status-sheet"), list = document.getElementById("status-list");
    const notice = document.getElementById("progress"); // only on the Photos page
    let timer = null, scanned = false, latest = 0;

    const percent = part => `${Math.floor(part * 100)}%`;
    const timeLeft = left => left === null ? "" : `${timeInWords(left)} left`;
    const joined = (...some) => some.filter(Boolean).join(", ");

    // { title, lines, part } in short. A part of null is not known yet, and
    // without one there is nothing to wait for.
    function inShort({ failed, loading, download, scan, library }) {
        if (failed) return { title: "Photos cannot be added", lines: ["Open this to see why"], stopped: true };
        if (download) {
            return { title: "Getting ready", lines: [`Downloading, ${sizeInWords(download.done)} of ${sizeInWords(download.total)}`],
                part: download.total ? download.done / download.total : null };
        }
        // Every hour, and mostly there are none.
        if (scan && !scan.total) return { title: "Looking for new photos", lines: [], part: null, quiet: true };
        if (scan) {
            const all = amountInWords(scan.total, scan.size);
            if (loading) return { title: "Getting ready", lines: [scan.counting ? `Still counting: ${all}` : `${all} to add`], part: null };
            if (scan.counting) return { title: `Added ${scan.done.toLocaleString()} so far`, lines: [`Still counting: ${all}`], part: null };
            return { title: `Adding ${scan.done.toLocaleString()} of ${scan.total.toLocaleString()}`,
                lines: [joined(percent(scan.part || 0), timeLeft(scan.left))], part: scan.part || 0 };
        }
        const { photos, videos, size } = library;
        if (!photos && !videos) return { title: "No photos yet", lines: [] };
        return { title: itemsInWords(photos + videos), lines: [
            joined(photos && itemsInWords(photos, "photo", "photos"), videos && itemsInWords(videos, "video", "videos")), sizeInWords(size)] };
    }

    function element(tag, className, text) {
        const made = document.createElement(tag);
        made.className = className;
        if (text !== undefined) made.textContent = text;
        return made;
    }

    function setBar(bar, part) {
        bar.hidden = part === undefined;
        bar.classList.toggle("unknown", part === null);
        bar.firstElementChild.style.width = part === null ? "" : `${(part || 0) * 100}%`;
    }

    function newBar(part) {
        const bar = element("span", "status-bar");
        bar.append(element("i", ""));
        setBar(bar, part);
        return bar;
    }

    function showShort(short) {
        for (const button of buttons) {
            button.querySelector(".status-title").textContent = short.title;
            button.querySelector(".status-lines").replaceChildren(...short.lines.map(line => element("span", "", line)));
            setBar(button.querySelector(".status-bar"), short.part);
        }
        strip.hidden = short.quiet || short.part === undefined && !short.stopped;
    }

    // Every name in one line. The Folders page has them in full.
    const pen = document.createElement("canvas").getContext("2d");
    function shortenNames() {
        const names = [...list.querySelectorAll(".status-name")];
        const widths = names.map(name => name.clientWidth);
        names.forEach((name, at) => {
            if (!widths[at]) return; // not on the screen
            pen.font = getComputedStyle(name).font;
            name.textContent = shortAddress(name.title, text => pen.measureText(text).width <= widths[at]);
        });
    }

    // One folder, or a part of it: a name and what is known about it.
    function row(name, right, part, below, className) {
        const made = element("li", className);
        const line = element("div", "status-row");
        const called = element("span", "status-name", name);
        called.title = name;
        line.append(called, element("span", "status-right", right));
        made.append(line);
        if (part !== undefined) made.append(newBar(part));
        const last = element("div", "status-below");
        last.append(...below.filter(Boolean).map(text => element("span", "", text)));
        made.append(last);
        return made;
    }

    const STATES = { waiting: "waiting", done: "done", counting: "counting" };
    function scanRow(one, name, className) {
        const adding = one.state === "adding";
        const amount = adding || one.done && one.done < one.total
            ? `${one.done.toLocaleString()} of ${amountInWords(one.total, one.size)}`
            : one.total || one.state !== "done" ? amountInWords(one.total, one.size) : "Nothing new";
        return row(name, adding ? one.part === null ? "counting" : percent(one.part) : STATES[one.state],
            adding ? one.part : undefined, [amount, adding && timeLeft(one.left)], className);
    }

    function scanRows(scan) {
        const more = (number, end) => number ? [element("li", "status-more", `${itemsInWords(number, "more folder is", "more folders are")} ${end}`)] : [];
        return scan.folders.flatMap(folder => [
            scanRow(folder, folder.address, "status-folder"),
            ...more(folder.more_done, "done"),
            ...folder.parts.map(part => scanRow(part, part.name || "Directly in this folder", "status-part")),
            ...more(folder.more_waiting, "waiting")
        ]);
    }

    async function idleRows() {
        const res = await fetch("/api/folders");
        if (!res.ok) throw new Error(res.statusText);
        return (await res.json()).folders.map(folder => row(folder.address, folder.state === "away" ? "not connected" : "", undefined,
            [amountInWords(folder.photos, folder.size)], "status-folder"));
    }

    // The list, while it is open.
    async function showList(now, short, mine) {
        if (panel.hidden) return;
        const message = now.failed || (now.download ? `${short.lines[0]}. SortaPix needs this to recognize what is in your photos. It happens only once.` : "");
        const rows = now.scan ? scanRows(now.scan) : await idleRows();
        if (mine !== latest) return;
        document.getElementById("status-heading").textContent = now.scan ? short.title : now.library.photos + now.library.videos
            ? `${short.title}, ${sizeInWords(now.library.size)}` : short.title;
        const total = document.getElementById("status-total");
        const parts = now.scan && !now.failed && !now.download ? short.lines : message ? [message] : now.scan ? [] : short.lines.slice(0, 1);
        total.textContent = parts.join(", ");
        total.hidden = !parts.length;
        list.replaceChildren(...rows);
        shortenNames();
    }

    // Above the photos, for what stops them from appearing.
    function showNotice({ failed, download, scan }) {
        if (!notice) return;
        notice.hidden = !failed && !download;
        if (notice.hidden) return;
        const bar = notice.querySelector("progress");
        notice.querySelector("p").textContent = failed || "Downloading what SortaPix needs to recognize what is in your photos: "
            + `${sizeInWords(download.done)} of ${sizeInWords(download.total)}. This happens only once.${scan ? " Your photos appear here after that." : ""}`;
        bar.hidden = Boolean(failed);
        if (!failed && download.total) Object.assign(bar, { max: download.total, value: download.done });
        else bar.removeAttribute("value");
    }

    const inUse = () => document.body.classList.contains("select-mode") || currentGallery.shown
        || document.querySelector(".dropdown:not(.hidden)");

    async function ask() {
        clearTimeout(timer);
        const mine = ++latest;
        let wait = ASK_IDLE_MS;
        try {
            // Not the fetch that leads to the login: nobody has done anything here.
            const res = await plainFetch("/api/progress");
            if (!res.ok) throw new Error(res.statusText);
            const now = await res.json();
            if (mine !== latest) return;
            const short = inShort(now);
            showShort(short);
            showNotice(now);
            if (now.scan?.total) scanned = true;
            // Until now each photo was put first when it came. Sort them by date,
            // but not while someone does something with them.
            if (!now.scan && scanned && (!notice || !inUse())) {
                scanned = false;
                if (notice) renewTiles();
            }
            if (scanned || (now.scan || now.download || now.loading) && !now.failed) wait = ASK_AGAIN_MS;
            await showList(now, short, mine);
        } catch (error) {
            console.error("The progress could not be loaded:", error);
        }
        if (mine === latest && !document.hidden) timer = setTimeout(ask, wait);
    }

    setUpMenu(buttons, panel, ask);
    new ResizeObserver(shortenNames).observe(list);
    document.addEventListener("visibilitychange", () => document.hidden ? clearTimeout(timer) : ask());
    document.querySelectorAll("[data-scan]").forEach(button => button.addEventListener("click", () => setTimeout(ask, 1000)));
    ask();
})();
