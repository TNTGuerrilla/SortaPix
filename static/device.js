// static/device.js: which layout this device gets. Loaded before the styles, so
// that a page never shows the wrong one first.
//
// Phones and tablets get the layout for fingers whichever way they are held, and
// computers get it in a narrow window. With "Desktop site" in its menu, a browser
// says that it runs on a computer, so that gives the layout for computers.
const isMobile = () => document.documentElement.classList.contains("mobile");
(() => {
    // An iPad always says that it is a Mac, but no Mac has a touch screen.
    const iPad = /Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1;
    const handheld = iPad || /Android|iPhone|iPad|iPod|Mobile/.test(navigator.userAgent);
    const narrow = window.matchMedia("(max-width: 600px)");
    const choose = () => document.documentElement.classList.toggle("mobile", handheld || narrow.matches);
    narrow.addEventListener("change", choose);
    choose();
})();
