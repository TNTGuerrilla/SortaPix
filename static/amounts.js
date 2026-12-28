// static/amounts.js: numbers, sizes and times as people say them.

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
