// static/dialogs.js

const dialogModal = document.getElementById("dialog-modal");
const dialogTitle = document.getElementById("dialog-title");
const dialogMessage = document.getElementById("dialog-message");
const dialogInputContainer = document.getElementById("dialog-input-container");
const dialogInput = document.getElementById("dialog-input");
const dialogCancel = document.getElementById("dialog-cancel");
const dialogConfirm = document.getElementById("dialog-confirm");

let activeResolver = null;

function showDialog(title, message, options = {}) {
    return new Promise((resolve) => {
        dialogTitle.textContent = title;
        dialogMessage.textContent = message;
        
        if (options.showInput) {
            dialogInputContainer.classList.remove("hidden");
            dialogInput.value = options.defaultValue || "";
            setTimeout(() => dialogInput.focus(), 100);
        } else {
            dialogInputContainer.classList.add("hidden");
        }

        if (options.hideCancel) {
            dialogCancel.classList.add("hidden");
        } else {
            dialogCancel.classList.remove("hidden");
        }

        dialogConfirm.textContent = options.confirmText || "OK";
        
        dialogModal.style.display = "flex";
        
        const cleanup = () => {
            dialogModal.style.display = "none";
            dialogConfirm.onclick = null;
            dialogCancel.onclick = null;
            window.removeEventListener("keydown", handleKey);
        };

        const handleKey = (e) => {
            if (e.key === "Enter") {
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

        window.addEventListener("keydown", handleKey);
    });
}

window.customAlert = (message, title = "Notification") => {
    return showDialog(title, message, { hideCancel: true });
};

window.customConfirm = (message, title = "Confirm") => {
    return showDialog(title, message);
};

window.customPrompt = (message, defaultValue = "", title = "Input") => {
    return showDialog(title, message, { showInput: true, defaultValue });
};
