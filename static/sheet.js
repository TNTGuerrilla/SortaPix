// static/sheet.js: the sheet with photos that comes up over the map on a phone.
// It rests at one of three heights, which the styles know by data-stop: 0 is a
// line at the bottom, 1 is half of the screen, 2 is nearly all of it.
function setUpSheet(sheet, scroller, rests) {
    const LAST = 2, FAST = 0.4; // pixels in a millisecond
    const button = document.getElementById("sheet-btn");
    let grip = null, forget = () => {};
    const stop = () => Number(sheet.dataset.stop);

    function rest(at) {
        const before = stop();
        sheet.classList.remove("dragging");
        sheet.style.height = "";
        sheet.dataset.stop = at;
        button.setAttribute("aria-expanded", String(at > 0));
        reach();
        if (at === 0) scroller.scrollTop = 0;
        if (at === before) return;
        if (!at || !before) {
            forget();
            forget = at ? backCloses(() => rest(0)) : () => {};
        }
        rests(at);
    }

    // What is below the screen is not for keys and screen readers. A window can
    // become wide, and then the photos are in a panel.
    function reach() {
        scroller.inert = isMobile() && stop() === 0;
    }

    // The heights in pixels, whatever the screen is like now.
    function heights() {
        const [height, line] = [sheet.parentElement.clientHeight, sheet.querySelector(".map-list-head").offsetHeight];
        return [line, height / 2, height - 72];
    }

    sheet.addEventListener("touchstart", event => {
        const { clientX: x, clientY: y } = event.touches[0];
        letGo(event); // another finger ends it
        grip = isMobile() && event.touches.length === 1 && !event.target.closest(".dropdown")
            ? { x, y, from: sheet.offsetHeight, onHead: Boolean(event.target.closest(".map-list-head")), pulls: null, seen: [] } : null;
    }, { passive: true });

    sheet.addEventListener("touchmove", event => {
        if (!grip) return;
        const { clientX: x, clientY: y } = event.touches[0], down = y - grip.y;
        if (grip.pulls === null) {
            if (Math.hypot(x - grip.x, down) < 3) return;
            // The whole sheet scrolls its photos, and only comes down from their top.
            grip.pulls = Math.abs(down) > Math.abs(x - grip.x)
                && (grip.onHead || stop() < LAST || (down > 0 && scroller.scrollTop <= 0));
        }
        if (!grip.pulls || !event.cancelable) return;
        event.preventDefault();
        const [least, , most] = heights();
        grip.height = Math.min(most, Math.max(least, grip.from - down));
        grip.seen = [...grip.seen.filter(([at]) => event.timeStamp - at < 100), [event.timeStamp, y]];
        sheet.classList.add("dragging");
        sheet.style.height = `${grip.height}px`;
    }, { passive: false });

    const letGo = event => {
        const held = grip;
        grip = null;
        if (!held?.pulls || held.height === undefined) return;
        const all = heights(), [first, last] = [held.seen[0], held.seen.at(-1)];
        const speed = event.timeStamp - last[0] < 60 ? (last[1] - first[1]) / Math.max(1, last[0] - first[0]) : 0;
        const nearest = all.reduce((best, height, i) =>
            Math.abs(height - held.height) < Math.abs(all[best] - held.height) ? i : best, 0);
        if (speed < -FAST) rest(Math.max(0, all.findIndex(height => height > held.height)) || LAST);
        else if (speed > FAST) rest(Math.max(0, all.findLastIndex(height => height < held.height)));
        else rest(nearest);
    };
    sheet.addEventListener("touchend", letGo);
    sheet.addEventListener("touchcancel", letGo);

    reach();
    new MutationObserver(reach).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    // For a mouse, the keys and screen readers.
    sheet.querySelector(".map-list-head").addEventListener("click", () => { if (isMobile()) rest(stop() ? 0 : 1); });
    return { stop, rest };
}
