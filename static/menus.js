// static/menus.js: menus that open from a button, or one of several, and close
// again. `opened` is called each time it opens.
function setUpMenu(buttons, menu, opened = () => {}) {
    buttons = [buttons].flat().filter(Boolean);
    if (!buttons.length || !menu) return;
    let forget = () => {}, pressed = buttons[0];
    const onButton = target => buttons.some(button => button.contains(target));
    const isOpen = () => !menu.hidden;
    const set = open => {
        if (open === isOpen()) return;
        menu.hidden = !open;
        buttons.forEach(button => button.setAttribute("aria-expanded", String(open)));
        if (open) forget = backCloses(() => set(false));
        else forget();
        if (open) opened();
    };

    buttons.forEach(button => button.addEventListener("click", () => {
        pressed = button;
        set(!isOpen());
    }));
    document.addEventListener("click", event => {
        // The dark part around a sheet is the menu itself.
        const outside = !menu.contains(event.target) || event.target === menu;
        if (isOpen() && outside && !onButton(event.target)) set(false);
    }, true);
    menu.addEventListener("focusout", event => {
        if (event.relatedTarget && !menu.contains(event.relatedTarget) && !onButton(event.relatedTarget)) set(false);
    });
    menu.addEventListener("click", event => {
        if (event.target.closest("[data-scan], [data-status]")) set(false);
    });
    // Back can bring the page again as it was left.
    window.addEventListener("pagehide", () => set(false));
    // On the window, so before anything else that Escape would close.
    window.addEventListener("keydown", event => {
        if (!isOpen() || event.key !== "Escape") return;
        event.stopImmediatePropagation(); // one Escape closes one thing
        set(false);
        // The one that was pressed may be in another menu, which is closed now.
        (pressed.offsetWidth ? pressed : buttons.find(button => button.offsetWidth) || document.getElementById("more-btn")).focus();
    }, true);
}

setUpMenu(document.getElementById("profile-btn"), document.getElementById("profile-menu"));
setUpMenu(document.getElementById("more-btn"), document.getElementById("more-sheet"));
