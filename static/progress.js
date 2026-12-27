// static/progress.js: what a scan is doing, above the photos. On the first
// start that includes the download of the models.
(function () {
    const ASK_AGAIN_MS = 2000;
    const box = document.getElementById("progress");
    const text = box.querySelector("p"), bar = box.querySelector("progress");
    let timer = null, scanned = false;

    const size = bytes => bytes < 1e9 ? `${Math.round(bytes / 1e6).toLocaleString()} MB` : `${(bytes / 1e9).toFixed(1)} GB`;

    // { text, done, total } or null. Without a total, nobody knows how long it takes.
    function describe({ failed, loading, download, scan }) {
        if (failed) return { text: failed, stopped: true };
        if (download) {
            return { ...download, text: `Downloading what SortaPix needs to recognize what is in your photos: ${size(download.done)} of ${size(download.total)}. `
                + `This happens only once.${scan ? " Your photos appear here after that." : ""}` };
        }
        if (!scan) return null;
        if (!scan.total) return { text: "Looking for photos in your folders." };
        if (loading) return { text: `Getting ready to add ${scan.total.toLocaleString()} new ${scan.total === 1 ? "file" : "files"}.` };
        return { ...scan, text: `Adding your photos and videos: ${scan.done.toLocaleString()} of ${scan.total.toLocaleString()}.` };
    }

    function show(now) {
        const news = describe(now);
        box.hidden = !news;
        if (!news) return;
        text.textContent = news.text;
        bar.hidden = Boolean(news.stopped);
        if (news.total) Object.assign(bar, { max: news.total, value: news.done });
        else bar.removeAttribute("value");
    }

    const inUse = () => document.body.classList.contains("select-mode") || currentGallery.shown
        || document.querySelector(".dropdown:not(.hidden)");

    async function ask() {
        clearTimeout(timer);
        let now = null;
        try {
            const res = await fetch("/api/progress");
            if (!res.ok) throw new Error(res.statusText);
            now = await res.json();
        } catch (error) {
            console.error("The progress could not be loaded:", error);
            if (!box.hidden) timer = setTimeout(ask, 5 * ASK_AGAIN_MS);
            return;
        }
        show(now);
        if (now.scan?.total) scanned = true;
        // Until now each photo was put first when it came. Sort them by date,
        // but not while someone does something with them.
        if (!now.scan && scanned && !inUse()) {
            scanned = false;
            renewTiles();
        }
        const goesOn = now.scan || now.download || now.loading;
        if (!document.hidden && (scanned || goesOn && !now.failed)) timer = setTimeout(ask, ASK_AGAIN_MS);
    }

    document.addEventListener("visibilitychange", () => { if (!document.hidden) ask(); });
    document.querySelectorAll("[data-scan]").forEach(button => button.addEventListener("click", () => setTimeout(ask, 1000)));
    ask();
})();
