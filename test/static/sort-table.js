(function () {
    const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

    // ----- Read a cell as text -----
    function cellText(td) {
        if (td.dataset.sort !== undefined) return td.dataset.sort.trim();
        const input = td.querySelector("input");
        if (input) return input.value.trim();
        const clone = td.cloneNode(true);
        clone.querySelectorAll("small").forEach(s => s.remove());   // "(you)", "added to stock"
        return clone.textContent.replace(/\s+/g, " ").trim();
    }

    // ----- "Rp 175.000", "1,250.50", "5.000 short", "12%" become numbers -----
    function toNumber(raw) {
        const t = raw.replace(/Rp/gi, "").replace(/\s+/g, "");
        if (/^balanced$/i.test(t)) return 0;

        const m = t.match(/^(-?[\d.,]+)(%|short|over)?$/i);
        if (!m) return null;

        let n = m[1];
        const neg = n.startsWith("-");
        n = n.replace("-", "");
        const dot = n.lastIndexOf("."), comma = n.lastIndexOf(",");

        if (dot > -1 && comma > -1) {                 // both: the last one is the decimal mark
            const dec = dot > comma ? "." : ",";
            const thou = dec === "." ? "," : ".";
            n = n.split(thou).join("").replace(dec, ".");
        } else if (dot > -1 || comma > -1) {          // one kind
            const sep = dot > -1 ? "." : ",";
            const count = n.split(sep).length - 1;
            const after = n.length - n.lastIndexOf(sep) - 1;
            n = (count > 1 || after === 3) ? n.split(sep).join("") : n.replace(sep, ".");
        }

        let v = parseFloat(n);
        if (isNaN(v)) return null;
        if (neg) v = -v;
        if (/short/i.test(m[2] || "")) v = -Math.abs(v);   // "short" counts as negative
        return v;
    }

    // ----- "17 Nov 2026" becomes a date number -----
    function toDate(raw) {
        const m = raw.match(/^(\d{1,2}) ([A-Za-z]{3,9}),? (\d{4})/);
        if (!m) return null;
        const ts = Date.parse(m[1] + " " + m[2] + " " + m[3]);
        return isNaN(ts) ? null : ts;
    }

    function readKey(td) {
        const text = cellText(td);
        const empty = text === "" || text === "-" || text === "\u2014";
        let num = null;
        if (!empty) {
            num = toNumber(text);
            if (num === null) num = toDate(text);
        }
        return { text, num, empty };
    }

    // ----- Sort the rows of one table by one column -----
    function sortRows(tbody, col, direction) {
        const rows = [...tbody.rows];

        if (direction === "none") {                      // back to the original order
            rows.sort((a, b) => a.dataset.row - b.dataset.row);
        } else {
            const keys = new Map(rows.map(tr => [tr, readKey(tr.cells[col])]));

            // A column is "numeric" when most of its filled cells are numbers
            const filled = [...keys.values()].filter(k => !k.empty);
            const numeric = filled.length > 0 &&
                filled.filter(k => k.num !== null).length >= filled.length / 2;
            if (numeric) keys.forEach(k => { if (k.num === null) k.empty = true; });

            const dir = direction === "ascending" ? 1 : -1;
            rows.sort((a, b) => {
                const ka = keys.get(a), kb = keys.get(b);
                if (ka.empty && kb.empty) return 0;
                if (ka.empty) return 1;                  // empty cells always go last
                if (kb.empty) return -1;
                const r = numeric ? ka.num - kb.num : collator.compare(ka.text, kb.text);
                return r * dir;
            });
        }
        rows.forEach(tr => tbody.appendChild(tr));
    }

    // ----- Set up every table -----
    document.querySelectorAll("table").forEach(table => {
    if (table.hasAttribute("data-server-sort")) return;   // sorted by the database
        const tbody = table.tBodies[0];
        const headRow = table.tHead && table.tHead.rows[0];
        if (!tbody || !headRow) return;

        [...tbody.rows].forEach((tr, i) => { tr.dataset.row = i; });   // remember the original order

        const sortable = [];
        [...headRow.cells].forEach((th, col) => {
            if (th.classList.contains("actions")) return;              // Edit / Delete columns
            if (!th.textContent.trim()) return;
            const first = tbody.rows[0] && tbody.rows[0].cells[col];
            if (first && first.querySelector(".pw-cell")) return;      // passwords are not sortable

            th.classList.add("sortable");
            th.tabIndex = 0;
            th.setAttribute("aria-sort", "none");
            sortable.push(th);

            const run = () => {
                const current = th.getAttribute("aria-sort");
                const next = current === "none" ? "ascending"
                           : current === "ascending" ? "descending" : "none";
                sortable.forEach(h => h.setAttribute("aria-sort", "none"));
                th.setAttribute("aria-sort", next);
                sortRows(tbody, col, next);
            };

            th.addEventListener("click", e => {
                if (e.target.closest("button, a, input")) return;
                run();
            });
            th.addEventListener("keydown", e => {
                if (e.key === "Enter" || e.key === " ") { e.preventDefault(); run(); }
            });
        });
    });
})();