// static/account.js: one's own picture and color.
document.addEventListener("DOMContentLoaded", () => {
    const file = document.getElementById("picture-file");

    async function send(address, form, done = () => location.reload()) {
        try {
            const response = await fetch(address, { method: "POST", body: form });
            if (response.ok) return done();
            const answer = await response.json().catch(() => ({}));
            customAlert(answer.error || "This could not be saved.", "Account");
        } catch (error) {
            customAlert("SortaPix could not be reached.", "Account");
        }
    }

    document.getElementById("picture-choose").addEventListener("click", () => file.click());
    document.getElementById("picture-remove")?.addEventListener("click", () => send("/account/picture/remove"));
    file.addEventListener("change", () => {
        if (!file.files.length) return;
        const address = URL.createObjectURL(file.files[0]);
        file.value = ""; // so that the same file can be chosen again
        cropImage(address, picture => {
            const form = new FormData();
            form.append("file", picture, "picture.jpg");
            return send("/account/picture", form);
        }, () => URL.revokeObjectURL(address));
    });
    document.querySelectorAll('input[name="color"]').forEach(choice => {
        choice.addEventListener("change", () => send("/account/color", new URLSearchParams({ color: choice.value }), () => {
            document.querySelectorAll(".avatar").forEach(avatar => { avatar.style.backgroundColor = choice.value; });
        }));
    });
});
