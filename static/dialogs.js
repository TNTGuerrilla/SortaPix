// static/dialogs.js

const dialogModal = document.getElementById("dialog-modal");
const dialogTitle = document.getElementById("dialog-title");
const dialogMessage = document.getElementById("dialog-message");
const dialogInputContainer = document.getElementById("dialog-input-container");
const dialogInput = document.getElementById("dialog-input");
const dialogCancel = document.getElementById("dialog-cancel");
const dialogConfirm = document.getElementById("dialog-confirm");
const dialogExtra = document.getElementById("dialog-extra");

// What a prompt resolves to when its extra button is clicked. Not a string, so
// nothing the user types can be mistaken for it.
const DIALOG_EXTRA = Symbol("extra");

// Takes away the dialog that is open.
let cleanUpDialog = () => {};

function showDialog(title, message, options = {}) {
    return new Promise((resolve) => {
        cleanUpDialog();
        dialogTitle.textContent = title;
        dialogMessage.textContent = message;
        
        if (options.showInput) {
            dialogInputContainer.classList.remove("hidden");
            dialogInput.value = options.defaultValue || "";
            setTimeout(() => dialogInput.focus(), 100);
        } else if (options.safe) {
            // Enter then does nothing that was not chosen.
            setTimeout(() => dialogCancel.focus(), 100);
            dialogInputContainer.classList.add("hidden");
        } else {
            dialogInputContainer.classList.add("hidden");
        }

        if (options.hideCancel) {
            dialogCancel.classList.add("hidden");
        } else {
            dialogCancel.classList.remove("hidden");
        }

        dialogConfirm.textContent = options.confirmText || "OK";
        dialogExtra.textContent = options.extraText || "";
        dialogExtra.classList.toggle("hidden", !options.extraText);
        
        dialogModal.style.display = "flex";
        
        const forget = backCloses(() => (options.hideCancel ? dialogConfirm : dialogCancel).click());
        const cleanup = cleanUpDialog = () => {
            cleanUpDialog = () => {};
            forget();
            dialogModal.style.display = "none";
            dialogConfirm.onclick = null;
            dialogCancel.onclick = null;
            dialogExtra.onclick = null;
            window.removeEventListener("keydown", handleKey);
        };

        const handleKey = (e) => {
            if (e.key === "Enter" && e.target.tagName === "BUTTON") {
                return; // Enter already clicks the focused button.
            } else if (e.key === "Enter") {
                dialogConfirm.click();
            } else if (e.key === "Escape" && !options.hideCancel) {
                dialogCancel.click();
            }
        };

        dialogConfirm.onclick = () => {
            const val = options.showInput ? dialogInput.value : true;
            cleanup();
            resolve(val);
        };

        dialogCancel.onclick = () => {
            cleanup();
            resolve(null);
        };

        dialogExtra.onclick = () => {
            cleanup();
            resolve(DIALOG_EXTRA);
        };

        window.addEventListener("keydown", handleKey);
    });
}

window.customAlert = (message, title = "Notification") => {
    return showDialog(title, message, { hideCancel: true });
};

window.customConfirm = (message, title = "Confirm") => {
    return showDialog(title, message);
};

window.customPrompt = (message, defaultValue = "", title = "Input", options = {}) => {
    return showDialog(title, message, { ...options, showInput: true, defaultValue });
};
