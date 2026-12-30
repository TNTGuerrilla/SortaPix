// static/amounts.js: numbers, sizes, times and addresses as people read them.

function sizeInWords(bytes) {
    const units = ["KB", "MB", "GB", "TB"];
    let size = bytes / 1024, unit = 0;
    // 1023.96 MB would be shown as 1024.0 MB
    while (unit < units.length - 1 && size >= (unit ? 1023.95 : 1023.5)) {
        size /= 1024;
        unit++;
    }
    return `${unit ? size.toFixed(1) : bytes && Math.max(1, Math.round(size))} ${units[unit]}`;
}

const itemsInWords = (number, one = "item", many = "items") => `${number.toLocaleString()} ${number === 1 ? one : many}`;

// "1,125 items, 1.4 TB"
const amountInWords = (number, bytes) => number ? `${itemsInWords(number)}, ${sizeInWords(bytes)}` : "0 items";

// Never more exact than an estimate can be.
function timeInWords(seconds) {
    if (seconds < 10) return "a few seconds";
    if (seconds < 55) return `about ${Math.ceil(seconds / 10) * 10} seconds`;
    const minutes = Math.max(1, Math.round(seconds / 60));
    if (minutes < 60) return `about ${itemsInWords(minutes, "minute", "minutes")}`;
    if (minutes < 24 * 60 - 5) {
        const rounded = Math.round(minutes / 10) * 10, rest = rounded % 60;
        return `about ${Math.floor(rounded / 60)} h${rest ? ` ${rest} min` : ""}`;
    }
    const hours = Math.round(seconds / 3600), rest = hours % 24;
    return `about ${itemsInWords(Math.floor(hours / 24), "day", "days")}${rest ? ` ${rest} h` : ""}`;
}

// A folder's address in one line, with as much of its end as fits:
// "Z:\...\Photos\11-21-2004". `fits` says whether a text does.
function shortAddress(address, fits) {
    if (fits(address)) return address;
    const mark = address.includes("\\") ? "\\" : "/";
    // The drive, or the computer it is on.
    const start = address.match(/^([a-z]:[\\/]|[\\/]{2}[^\\/]+[\\/]|[\\/]?)/i)[0];
    const names = address.slice(start.length).split(/[\\/]/).filter(Boolean);
    for (const before of [start, ""]) {
        for (let first = 1; first < names.length; first++) {
            const text = `${before}...${mark}${names.slice(first).join(mark)}`;
            if (fits(text)) return text;
        }
    }
    // Not even the last name fits, so its middle goes too.
    const letters = [...names.at(-1) ?? address], before = names.length > 1 ? `...${mark}` : "";
    for (let kept = letters.length - 1; kept > 2; kept--) {
        const text = `${before}${letters.slice(0, Math.ceil(kept / 2)).join("").trimEnd()}...${letters.slice(-Math.floor(kept / 2)).join("").trimStart()}`;
        if (fits(text)) return text;
    }
    return letters.join("");
}
