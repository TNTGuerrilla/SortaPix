// static/menus.js: menus that open from a button and close again.
function setUpMenu(button, menu) {
    if (!button || !menu) return;
    let forget = () => {};
    const isOpen = () => !menu.hidden;
    const set = open => {
        if (open === isOpen()) return;
        menu.hidden = !open;
        button.setAttribute("aria-expanded", String(open));
        if (open) forget = backCloses(() => set(false));
        else forget();
    };

    button.addEventListener("click", () => set(!isOpen()));
    document.addEventListener("click", event => {
        // The dark part around a sheet is the menu itself.
        const outside = !menu.contains(event.target) || event.target === menu;
        if (isOpen() && outside && !button.contains(event.target)) set(false);
    }, true);
    menu.addEventListener("focusout", event => {
        if (event.relatedTarget && !menu.contains(event.relatedTarget) && event.relatedTarget !== button) set(false);
    });
    menu.addEventListener("click", event => {
        if (event.target.closest("[data-scan]")) set(false);
    });
    // Back can bring the page again as it was left.
    window.addEventListener("pagehide", () => set(false));
    // On the window, so before anything else that Escape would close.
    window.addEventListener("keydown", event => {
        if (!isOpen() || event.key !== "Escape") return;
        event.stopImmediatePropagation(); // one Escape closes one thing
        set(false);
        button.focus();
    }, true);
}

setUpMenu(document.getElementById("profile-btn"), document.getElementById("profile-menu"));
setUpMenu(document.getElementById("more-btn"), document.getElementById("more-sheet"));
