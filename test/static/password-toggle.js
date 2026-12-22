document.addEventListener("click", function (e) {
    const btn = e.target.closest(".toggle-pw");
    if (!btn) return;

    const input = btn.parentElement.querySelector("input");
    const show = input.type === "password";

    input.type = show ? "text" : "password";
    btn.classList.toggle("is-visible", show);
    btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
});