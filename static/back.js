// static/back.js: on a phone or tablet, Back closes what is open on top of a page.
//
// The history gets one step for each thing that is open at the same time. A
// thing that is closed in another way leaves its step for the next one: going
// back in code could undo a link that was followed at the same moment. Back
// passes over a step that is left over.
const backCloses = (() => {
    const open = [];
    const steps = () => (history.state && history.state.open) || 0;
    let before = steps();

    window.addEventListener("popstate", () => {
        const wentBack = steps() < before;
        before = steps();
        if (!wentBack) return;
        if (open.length <= before) return history.back();
        while (open.length > before) open.pop()();
    });

    // `close` closes the thing. Returns what to call when it closed.
    return close => {
        if (!window.matchMedia("(max-width: 600px), (hover: none)").matches) return () => {};
        const entry = () => close();
        open.push(entry);
        if (steps() < open.length) {
            before = steps() + 1;
            history.pushState({ open: before }, "");
        }
        return () => {
            const at = open.indexOf(entry);
            if (at >= 0) open.splice(at, 1);
        };
    };
})();
