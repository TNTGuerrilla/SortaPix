// static/touch.js: what fingers do. Swipe between photos, hold to select.
(function () {
    const SWIPE = 50, HOLD_MS = 500, STILL = 10;  // pixels, milliseconds, pixels
    const VIDEO_CONTROLS = 80;                    // pixels at the bottom of a video

    // Swipe an opened photo to the side for the next or the previous one.
    const view = document.getElementById("media-view");
    let from = null;

    function canSwipe(event) {
        if (event.touches.length !== 1 || currentCropper) return false;
        if (window.visualViewport && window.visualViewport.scale > 1.01) return false;
        if (event.target.closest(".stack-strip, #selection-controls")) return false;
        const { target, touches: [finger] } = event;
        return target.tagName !== "VIDEO" || finger.clientY < target.getBoundingClientRect().bottom - VIDEO_CONTROLS;
    }

    view.addEventListener("touchstart", event => {
        from = canSwipe(event) ? { x: event.touches[0].clientX, y: event.touches[0].clientY } : null;
    }, { passive: true });
    view.addEventListener("touchcancel", () => { from = null; });
    view.addEventListener("touchend", event => {
        if (!from) return;
        const finger = event.changedTouches[0];
        const x = finger.clientX - from.x, y = finger.clientY - from.y;
        from = null;
        if (Math.abs(x) <= SWIPE || Math.abs(x) < 2 * Math.abs(y)) return;
        event.preventDefault(); // no click where the finger left
        if (x < 0) nextMedia();
        else prevMedia();
    });

    // Hold a photo of a gallery to start selecting with it.
    let hold = null;
    const letGo = () => {
        if (hold) clearTimeout(hold.timer);
        hold = null;
    };

    document.addEventListener("touchstart", event => {
        letGo();
        const tile = event.target.closest(".gallery .thumb[data-id]");
        if (!tile || event.touches.length !== 1 || event.target.closest("button, .dropdown")) return;
        const { clientX: x, clientY: y } = event.touches[0];
        hold = { x, y, done: false, timer: setTimeout(() => { hold.done = true; selectFrom(tile); }, HOLD_MS) };
    }, { passive: true });
    document.addEventListener("touchmove", event => {
        if (!hold || hold.done) return;
        const finger = event.touches[0];
        if (Math.hypot(finger.clientX - hold.x, finger.clientY - hold.y) >= STILL) letGo();
    }, { passive: true });
    document.addEventListener("touchcancel", letGo);
    document.addEventListener("touchend", event => {
        if (hold && hold.done) event.preventDefault(); // it selected, so it is not a tap
        letGo();
    }, { passive: false });
    // The browser's own menu for an image, and dragging it, start by holding too.
    ["contextmenu", "dragstart"].forEach(name => document.addEventListener(name, event => {
        if (hold) event.preventDefault();
    }));

    // On a phone a menu covers the lower part of the screen. A tap next to it
    // only closes it.
    document.addEventListener("click", event => {
        if (!window.matchMedia("(max-width: 600px)").matches || event.target.closest(".dropdown")) return;
        if (!document.querySelector(".dropdown:not(.hidden)")) return;
        event.preventDefault();
        event.stopPropagation();
        closeDropdowns();
    }, true);
})();
