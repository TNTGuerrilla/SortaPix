// static/gestures.js: what fingers do with an opened photo. Swipe to the side
// for the next one, up for its details and down to close it. Pinch or tap twice
// to zoom, and pinch a photo that is not zoomed in to close it.
(function () {
    const STILL = 10, SWIPE = 50, FLICK = 0.5;      // pixels, pixels, pixels per millisecond
    const TAP_MS = 300, TAP_NEAR = 40;              // two taps that belong together
    const ZOOM_TAP = 2.5, ZOOM_MOST = 8, CLOSES = 0.8;
    const GAP = 16, SLIDE_MS = 200;                 // between two photos
    const TRAY_FASTEST = 80, TRAY_MS = 180;         // for the rest of its way
    const TRAY = 0.55, TRAY_LEAST = 0.2, TRAY_MOST = 0.85; // of the screen
    const VIDEO_CONTROLS = 80;                      // pixels at the bottom of a video

    const modal = document.getElementById("media-modal");
    const view = document.getElementById("media-view");
    const tray = document.getElementById("media-sidebar");

    // What a finger does goes to the element it touched, also when that has left
    // the page since. So this listens there, and not further up.
    const follow = (event, listeners) => Object.entries(listeners).forEach(([name, listener]) =>
        event.target.addEventListener(name, listener, { passive: false }));

    const between = (least, value, most) => Math.min(Math.max(value, least), most);
    const stageNow = () => view.querySelector(".media-stage:not(.beside)");
    const canZoom = () => !currentGallery.shown.video;
    const trayIsOpen = () => modal.classList.contains("with-details");

    // How a photo is shown: its size, and how far its middle is from that of the view.
    const PLAIN = { size: 1, x: 0, y: 0 };
    const placeOf = stage => stage.place || PLAIN;
    function put(stage, place, slowly = false) {
        stage.place = place;
        stage.style.transition = `transform ${slowly ? SLIDE_MS : 0}ms ease-out, translate var(--tray-ms, 180ms) ease-out`;
        stage.style.transform = place === PLAIN ? "" : `translate(${place.x}px, ${place.y}px) scale(${place.size})`;
        if (!stage.classList.contains("beside")) sayZoomed(place.size > 1);
    }

    function sayZoomed(zoomed) {
        view.classList.toggle("enlarged", zoomed);
        document.getElementById("viewer-zoom").setAttribute("aria-pressed", String(zoomed));
    }

    // Keep a zoomed photo from leaving the view.
    function inside(stage, place) {
        const picture = stage.querySelector("img, video");
        const { width, height } = shownSize(picture);
        const room = (length, whole) => Math.max(0, (length * place.size - whole) / 2);
        const sideways = room(width, view.clientWidth), upright = room(height, view.clientHeight);
        return { size: place.size, x: between(-sideways, place.x, sideways), y: between(-upright, place.y, upright) };
    }

    // Another size, with the same part of the photo under this point.
    function zoomed(place, size, point, from = point) {
        const box = view.getBoundingClientRect();
        const middle = { x: box.left + box.width / 2, y: box.top + box.height / 2 };
        const scale = size / place.size;
        return {
            size,
            x: point.x - middle.x - (from.x - middle.x - place.x) * scale,
            y: point.y - middle.y - (from.y - middle.y - place.y) * scale
        };
    }

    // How much of the page is dark behind the photo, from 0 to 1.
    const shade = amount => modal.style.setProperty("--shade", amount);

    function settle(stage) {
        shade(1);
        const place = placeOf(stage);
        put(stage, place.size < 1.05 ? PLAIN : inside(stage, { ...place, size: Math.min(place.size, ZOOM_MOST) }), true);
    }

    // The next and the previous photo wait beside the one that is shown.
    let beside = {};
    function bringNeighbours() {
        beside = {};
        readAhead(); // in case that failed before
        [-1, 1].forEach(step => {
            const media = currentGallery.tiles[currentGallery.currentIndex + step];
            if (!media) return;
            const stage = document.createElement("div");
            stage.className = "media-stage beside";
            const preview = showPreview(stage, media);
            view.appendChild(stage);
            beside[step] = { stage, preview, id: media.id };
        });
    }

    function slideTo(stage, x, slowly) {
        put(stage, { size: 1, x, y: 0 }, slowly);
        Object.entries(beside).forEach(([step, { stage: other }]) =>
            put(other, { size: 1, x: x + step * (view.clientWidth + GAP), y: 0 }, slowly));
    }

    // The end of a slide that is on its way. A quick finger does not wait for it.
    let ending = null;
    function finishSlide() {
        if (!ending) return;
        clearTimeout(ending.timer);
        const { then } = ending;
        ending = null;
        then();
    }

    function endSlide(stage, moved, speed) {
        const step = moved < 0 ? 1 : -1;
        const chosen = beside[step];
        const goes = chosen && Math.abs(moved) > SWIPE && speed * -step > -FLICK;
        const { shown } = currentGallery;
        slideTo(stage, goes ? -step * (view.clientWidth + GAP) : 0, true);
        const then = () => {
            Object.values(beside).forEach(({ stage: other }) => other.remove());
            beside = {};
            // Closed, or another photo was opened, meanwhile.
            if (!goes || currentGallery.shown !== shown) return;
            // Something that was hidden or deleted can have moved the others.
            const at = findTile(chosen.id, currentGallery.currentIndex + step);
            if (at >= 0) goToTile(at, chosen.preview);
            else put(stage, PLAIN, true);
        };
        ending = { then, timer: setTimeout(finishSlide, calm() ? 0 : SLIDE_MS) };
    }

    // The tray with the details, by how much of the screen it takes.
    const trayShare = () => parseFloat(modal.style.getPropertyValue("--tray")) / 100 || 0;
    const setTray = share => modal.style.setProperty("--tray", `${100 * share}dvh`);
    let traySize = TRAY;
    // The quicker the finger, the sooner it is there.
    const timeTo = (share, speed) =>
        between(TRAY_FASTEST, Math.abs(share - trayShare()) * window.innerHeight / 2 / Math.abs(speed || 0.01), TRAY_MS);
    window.trayMoves = open => {
        modal.style.removeProperty("--tray-ms");
        if (!modal.classList.contains("dragging")) setTray(open ? traySize : 0);
    };

    function dragTray(moved) {
        if (grip.share === undefined) {
            grip.share = trayIsOpen() ? trayShare() : 0;
            grip.opens = !trayIsOpen();
            modal.classList.add("dragging");
            if (grip.opens) toggleDetails(true);
        }
        setTray(between(0, grip.share - moved / window.innerHeight, TRAY_MOST));
    }

    function endTray(moved, speed) {
        modal.classList.remove("dragging");
        const share = trayShare();
        const closes = grip.opens ? moved > -SWIPE || speed > FLICK : share < TRAY_LEAST || speed > FLICK;
        if (!closes) traySize = grip.opens ? Math.max(share, traySize) : share;
        const time = timeTo(closes ? 0 : traySize, speed);
        if (closes) toggleDetails(false);
        else setTray(traySize);
        modal.style.setProperty("--tray-ms", `${time}ms`);
    }

    // What is going on: which finger, where it began, and what it turned out to do.
    let grip = null, tapped = null;
    const pointOf = touch => ({ x: touch.clientX, y: touch.clientY });
    const apart = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
    const halfway = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

    // The whole page is zoomed in, which only the browser can undo.
    const pageIsZoomed = () => Boolean(window.visualViewport) && window.visualViewport.scale > 1.01;
    window.visualViewport?.addEventListener("resize", () => view.classList.toggle("zoomed", pageIsZoomed()));

    function isForPhoto(event) {
        if (!currentGallery.shown || currentCropper || pageIsZoomed() || document.fullscreenElement) return false;
        if (document.querySelector(".dropdown:not(.hidden)")) return false;
        const { target, touches } = event;
        if (target.closest(".stack-strip, #selection-controls")) return false;
        return target.tagName !== "VIDEO" || touches.length > 1
            || touches[0].clientY < target.getBoundingClientRect().bottom - VIDEO_CONTROLS;
    }

    view.addEventListener("touchstart", event => {
        finishSlide();
        // Its element may be gone once a slide has ended.
        const stage = stageNow();
        if (!stage || !isForPhoto(event)) {
            if (!grip) return;
            return stop();
        }
        follow(event, { touchmove: move, touchend: end, touchcancel: stop });
        const points = [...event.touches].map(pointOf);
        if (points.length === 1) {
            const again = tapped && canZoom() && event.timeStamp - tapped.time < TAP_MS && apart(points[0], tapped.at) < TAP_NEAR;
            grip = { does: again ? "tap again" : "touch", id: event.touches[0].identifier, began: points[0], time: event.timeStamp, stage, place: placeOf(stage) };
        } else if (points.length === 2 && (!grip || ["touch", "tap again", "pan"].includes(grip.does))) {
            grip = { does: "pinch", began: halfway(...points), width: Math.max(1, apart(...points)), stage, place: placeOf(stage) };
        }
        tapped = null;
    }, { passive: true });

    // What a finger does is clear once it has moved a little.
    function decide(x, y) {
        if (grip.does === "tap again" && Math.abs(y) > Math.abs(x)) return "zoom";
        if (grip.place.size > 1) return "pan";
        if (Math.abs(x) > Math.abs(y)) {
            bringNeighbours();
            return "slide";
        }
        if (isMobile() && (y < 0 || trayIsOpen())) return "tray";
        return y > 0 ? "close" : "nothing";
    }

    function move(event) {
        if (!grip) return;
        if (event.cancelable) event.preventDefault();
        const { stage, place, began } = grip;
        if (grip.does === "pinch") {
            if (event.touches.length < 2) return;
            const [a, b] = [...event.touches].map(pointOf);
            const size = between(0.3, place.size * apart(a, b) / grip.width, canZoom() ? ZOOM_MOST : 1);
            put(stage, zoomed(place, size, halfway(a, b), began));
            return shade(place.size === 1 ? between(0, 2 * size - 1, 1) : 1);
        }
        const finger = [...event.touches].find(touch => touch.identifier === grip.id);
        if (!finger) return;
        const at = pointOf(finger), x = at.x - began.x, y = at.y - began.y;
        if (["touch", "tap again"].includes(grip.does)) {
            if (Math.hypot(x, y) < STILL) return;
            grip.does = decide(x, y);
        }
        const across = grip.does === "slide" ? at.x : at.y;
        const passed = event.timeStamp - (grip.lastTime ?? grip.time);
        if (passed > 0) grip.speed = (across - (grip.last ?? across)) / passed;
        Object.assign(grip, { last: across, lastTime: event.timeStamp });

        if (grip.does === "zoom") put(stage, inside(stage, zoomed(place, between(1, place.size * Math.exp(y / 120), ZOOM_MOST), began)));
        else if (grip.does === "pan") put(stage, inside(stage, { size: place.size, x: place.x + x, y: place.y + y }));
        else if (grip.does === "slide") slideTo(stage, beside[x < 0 ? 1 : -1] ? x : x / 3);
        else if (grip.does === "tray") dragTray(y);
        else if (grip.does === "close") {
            const left = 1 - between(0, y / view.clientHeight, 1);
            put(stage, { size: 0.5 + left / 2, x, y });
            shade(left);
        }
    }

    // Of a finger that is lifted. One that waited first has none.
    const speedAt = event => event.timeStamp - grip.lastTime < 100 && grip.speed || 0;

    function end(event) {
        if (!grip) return;
        const { does, stage, place, began } = grip;
        const speed = speedAt(event);
        if (does === "pinch") {
            if (event.touches.length > 1) return;
            const finger = event.touches[0], now = placeOf(stage);
            if (place.size === 1 && now.size < CLOSES) return leave();
            settle(stage);
            // The finger that is left can go on moving a zoomed photo.
            grip = finger && now.size > 1.05
                ? { does: "pan", id: finger.identifier, began: pointOf(finger), time: event.timeStamp, stage, place: placeOf(stage) } : null;
            return;
        }
        const finger = [...event.changedTouches].find(touch => touch.identifier === grip.id);
        if (!finger) return;
        const at = pointOf(finger), x = at.x - began.x, y = at.y - began.y;
        // Only a tap is also a click.
        if (does !== "touch" && event.cancelable) event.preventDefault();
        if (does === "touch" && event.timeStamp - grip.time < TAP_MS && !event.target.closest(".face-box, button")) {
            tapped = { at, time: event.timeStamp };
        }
        if (does === "tap again") {
            put(stage, place.size > 1 ? PLAIN : inside(stage, zoomed(place, ZOOM_TAP, at)), true);
        } else if (does === "zoom" || does === "pan") settle(stage);
        else if (does === "slide") endSlide(stage, x, speed);
        else if (does === "tray") endTray(y, speed);
        else if (does === "close") {
            if (y > 2 * SWIPE || (y > SWIPE && speed > FLICK)) return leave();
            settle(stage);
        }
        grip = null;
    }

    function leave() {
        grip = null;
        closeMedia();
    }

    // The browser took over, or something opened under the finger.
    function stop() {
        if (!grip) return;
        const { does, stage } = grip;
        if (does === "slide") endSlide(stage, 0, 0);
        else if (does === "tray") endTray(0, 0);
        else settle(stage);
        grip = null;
    }

    // The tray itself: its handle, and pulling down what has nothing above it.
    tray.addEventListener("touchstart", event => {
        if (!isMobile() || !trayIsOpen() || event.touches.length !== 1 || event.target.closest("input")) return;
        const [finger] = event.touches;
        const handle = Boolean(event.target.closest(".tray-handle"));
        if (!handle && tray.scrollTop > 0) return;
        grip = { does: handle ? "tray" : "pull", id: finger.identifier, began: pointOf(finger), time: event.timeStamp };
        follow(event, { touchmove: moveTray, touchend: letTrayGo, touchcancel: letTrayGo });
    }, { passive: true });

    function moveTray(event) {
        if (!grip) return;
        const finger = [...event.touches].find(touch => touch.identifier === grip.id);
        if (!finger) return;
        const at = pointOf(finger), y = at.y - grip.began.y;
        if (grip.does === "pull") {
            if (Math.hypot(at.x - grip.began.x, y) < 4) return; // a tap
            // Up is for the browser: it scrolls what is in the tray.
            if (y <= 0 || Math.abs(at.x - grip.began.x) > y || !event.cancelable) {
                grip = null;
                return;
            }
            grip.does = "tray";
        }
        if (event.cancelable) event.preventDefault();
        const passed = event.timeStamp - (grip.lastTime ?? grip.time);
        if (passed > 0) grip.speed = (at.y - (grip.last ?? grip.began.y)) / passed;
        Object.assign(grip, { last: at.y, lastTime: event.timeStamp });
        dragTray(y);
    }

    function letTrayGo(event) {
        if (grip && grip.does === "tray" && grip.share !== undefined) {
            if (event.cancelable) event.preventDefault();
            endTray(grip.last - grip.began.y, event.type === "touchcancel" ? 0 : speedAt(event));
        }
        grip = null;
    }

    // A mouse: click twice or turn the wheel to zoom, and pull the photo around.
    const byMouse = event => currentGallery.shown && canZoom() && !currentCropper
        && !event.target.closest("button, .stack-strip");
    window.toggleZoom = point => {
        const stage = stageNow();
        if (!stage || !canZoom() || currentCropper) return;
        const box = view.getBoundingClientRect(), place = placeOf(stage);
        point ??= { x: box.left + box.width / 2, y: box.top + box.height / 2 };
        put(stage, place.size > 1 ? PLAIN : inside(stage, zoomed(place, ZOOM_TAP, point)), true);
    };
    // The arrow goes away at the last photo, and the next click is on that one.
    let beganOnButton = false;
    view.addEventListener("mousedown", event => {
        if (event.detail === 1) beganOnButton = Boolean(event.target.closest("button"));
    });
    view.addEventListener("dblclick", event => {
        if (byMouse(event) && !isMobile() && !beganOnButton && !event.target.closest(".face-box")) toggleZoom({ x: event.clientX, y: event.clientY });
    });
    view.addEventListener("wheel", event => {
        const stage = stageNow();
        if (!stage || !byMouse(event)) return;
        event.preventDefault();
        // In lines or in pixels. Two fingers on a touchpad say Ctrl, and move little.
        const turned = event.deltaY * (event.deltaMode ? 16 : 1) * (event.ctrlKey ? 5 : 1);
        const place = placeOf(stage), size = between(1, place.size * Math.exp(-turned / 400), ZOOM_MOST);
        put(stage, size === 1 ? PLAIN : inside(stage, zoomed(place, size, { x: event.clientX, y: event.clientY })));
    }, { passive: false });
    view.addEventListener("dragstart", event => event.preventDefault());
    view.addEventListener("mousedown", event => {
        const stage = stageNow(), place = stage && placeOf(stage);
        if (event.button || !place || place.size === 1 || !byMouse(event)) return;
        event.preventDefault();
        let moved = false;
        const pull = at => {
            const x = at.clientX - event.clientX, y = at.clientY - event.clientY;
            moved ||= Math.hypot(x, y) > 4;
            if (moved) put(stage, inside(stage, { size: place.size, x: place.x + x, y: place.y + y }));
        };
        window.addEventListener("mousemove", pull);
        window.addEventListener("mouseup", () => {
            window.removeEventListener("mousemove", pull);
            if (!moved) return;
            // The click that comes with it is not for the face it began on.
            const swallow = click => click.stopPropagation();
            window.addEventListener("click", swallow, { capture: true, once: true });
            setTimeout(() => window.removeEventListener("click", swallow, true));
        }, { once: true });
    });
    // The view got another size, by the window or by the panel beside it.
    new ResizeObserver(() => {
        const stage = !grip && currentGallery.shown && stageNow();
        if (stage && placeOf(stage).size > 1) put(stage, inside(stage, placeOf(stage)));
    }).observe(view);

    // Everything as it was, for the next photo that is opened.
    window.stopGestures = () => {
        if (ending) clearTimeout(ending.timer);
        ending = grip = tapped = null;
        beside = {};
        modal.classList.remove("dragging");
        shade(1);
        sayZoomed(false);
    };
    // The whole photo in its place, for marking something in it.
    window.showWhole = () => {
        const stage = stageNow();
        if (stage) put(stage, PLAIN);
    };
})();
