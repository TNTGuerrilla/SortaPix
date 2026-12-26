// static/menus.js: menus that open from a button and close again.
function setUpMenu(button, menu) {
    if (!button || !menu) return;
    const isOpen = () => !menu.hidden;
    const set = open => {
        menu.hidden = !open;
        button.setAttribute("aria-expanded", String(open));
    };

    button.addEventListener("click", () => set(!isOpen()));
    document.addEventListener("click", event => {
        if (isOpen() && !menu.contains(event.target) && !button.contains(event.target)) set(false);
    }, true);
    menu.addEventListener("focusout", event => {
        if (event.relatedTarget && !menu.contains(event.relatedTarget) && event.relatedTarget !== button) set(false);
    });
    document.addEventListener("keydown", event => {
        if (!isOpen() || event.key !== "Escape") return;
        event.stopImmediatePropagation(); // one Escape closes one thing
        set(false);
        button.focus();
    }, true);
}

setUpMenu(document.getElementById("profile-btn"), document.getElementById("profile-menu"));
