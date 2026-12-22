// ----- Menu button (phones) -----
const menuBtn = document.getElementById("menu-btn");
const sidebar = document.getElementById("sidebar");

if (menuBtn && sidebar) {
    menuBtn.addEventListener("click", () => {
        const open = sidebar.classList.toggle("open");
        menuBtn.setAttribute("aria-expanded", open);
        menuBtn.setAttribute("aria-label", open ? "Close menu" : "Open menu");
    });
}

// ----- Label every table cell with its column heading -----
function headerText(th) {
    for (const node of th.childNodes) {
        if (node.nodeType === 3 && node.textContent.trim()) return node.textContent.trim();
    }
    return th.textContent.trim();
}

document.querySelectorAll("table").forEach(table => {
    const heads = [...table.querySelectorAll("thead th")].map(headerText);
    table.querySelectorAll("tbody tr").forEach(tr => {
        [...tr.children].forEach((td, i) => { td.dataset.label = heads[i] || ""; });
    });
});