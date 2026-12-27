// static/touch.js: what fingers do on a page. For an opened photo see gestures.js.
(function () {
    const HOLD_MS = 500, STILL = 10;  // milliseconds, pixels

    // What a finger does goes to the element it touched, also when that has left
    // the page since. So this listens there, and not further up.
    const follow = (event, listeners) => Object.entries(listeners).forEach(([name, listener]) =>
        event.target.addEventListener(name, listener, { passive: name === "touchmove" }));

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
        hold = { x, y, done: false, timer: setTimeout(() => {
            if (!tile.isConnected) return;
            hold.done = true;
            selectFrom(tile);
        }, HOLD_MS) };
        follow(event, { touchmove: stillHolding, touchend: endHold, touchcancel: letGo });
    }, { passive: true });

    function stillHolding(event) {
        if (!hold || hold.done) return;
        const finger = event.touches[0];
        if (Math.hypot(finger.clientX - hold.x, finger.clientY - hold.y) >= STILL) letGo();
    }

    function endHold(event) {
        if (hold && hold.done) event.preventDefault(); // it selected, so it is not a tap
        letGo();
    }

    // The browser's own menu for an image, and dragging it, start by holding too.
    ["contextmenu", "dragstart"].forEach(name => document.addEventListener(name, event => {
        if (hold) event.preventDefault();
    }));

    // On a phone a menu covers the lower part of the screen. A tap next to it
    // only closes it.
    document.addEventListener("click", event => {
        if (!isMobile() || event.target.closest(".dropdown")) return;
        if (!document.querySelector(".dropdown:not(.hidden)")) return;
        event.preventDefault();
        event.stopPropagation();
        closeDropdowns();
    }, true);
})();
