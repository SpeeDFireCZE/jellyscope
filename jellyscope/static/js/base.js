// The basics every page needs - sign-in, the first-run wizard and the error
// page too, which do not stand on base.html and do not load app.js. Loaded
// in <head> WITHOUT `defer`: the theme has to be set before the page is
// drawn.
//
// Elements are handled declaratively here: a template writes a data-…
// attribute and this file knows what to do with it. Inline code (onclick=,
// onerror=…) is not let through by the CSP header - and it must not be: if
// it were, it would also run code smuggled into the page by a bug in how
// data are printed.
(function () {
    // Browser storage is only a convenience (a remembered theme). Where it is
    // blocked (Firefox with storage off, an extension, site data disallowed),
    // it throws or is missing altogether - and that exception must not take
    // down the rest of the file: the confirmation before deleting is
    // registered below it.
    function read(key) {
        try { return window.localStorage.getItem(key); } catch (e) { return null; }
    }
    function store(key, value) {
        try { window.localStorage.setItem(key, value); } catch (e) { /* the theme holds for this page only */ }
    }

    // The dark/light setting is read as early as possible, before the page
    // is drawn. If it were done later, the page would flash in the wrong
    // colours for a moment.
    var saved = read("jellyscope-theme");
    if (saved === "dark" || saved === "light") {
        document.documentElement.setAttribute("data-theme", saved);
    }

    function toggleTheme() {
        var root = document.documentElement;
        var current = root.getAttribute("data-theme");
        if (!current) {
            // So far the system setting decides the mode - find out which one it is
            // and switch to the other.
            current = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
        }
        var next = current === "dark" ? "light" : "dark";
        root.setAttribute("data-theme", next);
        store("jellyscope-theme", next);
    }

    // An image that fails to load (a poster Jellyfin does not have). The
    // image's `error` event does not bubble, hence the capture phase (`true`) -
    // and one listener on the whole document also covers fragments inserted later.
    //   data-on-error="hide"          the image hides
    //   data-on-error="remove"        the image leaves the DOM
    //   data-on-error="hide-parent"   the frame around it hides
    //   data-on-error="fallback"      the image hides and the frame shows
    //                                  the stand-in it holds ready
    //                                  (class `no-image`, macro poster)
    document.addEventListener("error", function (event) {
        var img = event.target;
        if (!img || !img.dataset || !img.dataset.onError) { return; }
        if (img.dataset.onError === "remove") {
            img.remove();
        } else if (img.dataset.onError === "hide-parent") {
            img.parentElement.style.display = "none";
        } else if (img.dataset.onError === "fallback") {
            img.style.display = "none";
            if (img.parentElement) { img.parentElement.classList.add("no-image"); }
        } else {
            img.style.display = "none";
        }
    }, true);

    // Clicks - delegated to the document, so they also work for content
    // added later.
    document.addEventListener("click", function (event) {
        var element = event.target.closest && event.target.closest(
            "[data-close-modal], [data-close-flash], [data-toggle-theme], [data-open-modal]");
        if (!element) { return; }
        if (element.hasAttribute("data-close-modal")) {
            element.closest("dialog").close();
        } else if (element.hasAttribute("data-close-flash")) {
            element.closest(".flash-toast").remove();
        } else if (element.hasAttribute("data-toggle-theme")) {
            toggleTheme();
        } else {
            var modal = document.getElementById(element.dataset.openModal);
            if (modal) { modal.showModal(); }
        }
    });

    // A window the server drew to be shown at once (Settings -> Database: whether to copy the data): open it modal,
    // so the keyboard and a screen reader land in it. Once the page is read - this script runs in its head.
    document.addEventListener("DOMContentLoaded", function () {
        document.querySelectorAll("dialog[data-open-on-load]").forEach(function (dialog) {
            if (typeof dialog.showModal === "function" && !dialog.open) { dialog.showModal(); }
        });
    });

    // A field changed: submit the form (a filter without a button), or show
    // the name of the chosen file (the file picker has its own look, the bare
    // field is hidden).
    //
    // A list walked through by the arrows is still being chosen from: it goes out with Enter or once the focus leaves
    // it. Sent at the first arrow, the page loaded anew and the focus was gone - nobody got to the third choice.
    var stepping = false;       // the change comes from a key pressed in a closed list
    var waiting = null;         // the list changed like that
    function send(field) {
        waiting = null;
        // requestSubmit, not submit(): it fires the submit event, so the confirmation
        // below and the demo's guard (app.js) see the form too.
        if (field.form.requestSubmit) { field.form.requestSubmit(); } else { field.form.submit(); }
    }
    document.addEventListener("keydown", function (event) {
        if (!event.target.matches || !event.target.matches("select[data-submit-on-change]")) { return; }
        if (event.key === "Enter" && waiting === event.target) {
            event.preventDefault();
            send(waiting);
        } else {
            stepping = event.key !== "Enter";
            setTimeout(function () { stepping = false; }, 0);
        }
    });
    document.addEventListener("focusout", function (event) {
        if (waiting && waiting === event.target) { send(waiting); }
    });
    document.addEventListener("change", function (event) {
        var field = event.target;
        if (field.hasAttribute("data-submit-on-change")) {
            if (stepping) { waiting = field; } else { send(field); }
        } else if (field.hasAttribute("data-file-name")) {
            field.parentNode.querySelector(".file-name").textContent =
                field.files.length ? field.files[0].name : field.dataset.fileName;
        }
    });

    // Confirmation before an irreversible action (delete, restore, restart).
    // Registered in <head>, i.e. before the other submit listeners - the
    // same as onsubmit= in the tag used to be: the question first, then the rest.
    //
    // And a form that writes goes out once. Deleting a title takes seconds (a backup first) and nothing moved on the
    // page meanwhile: the second press deleted nothing and its answer was what the person read ("Item not found.",
    // "Titles: 0"). Its buttons are grey until the answer comes. They are free again when the Back button brings the
    // page back, and after a minute - whoever stopped the loading is not left with a dead button.
    // `aria-disabled`, not `disabled`: that one Firefox remembers for the Back button, and the keyboard loses its place.
    var HOLD_MS = 60000;
    function hold(form, on) {
        if (on) { form.dataset.sent = "1"; } else { delete form.dataset.sent; }
        Array.prototype.forEach.call(form.elements, function (field) {
            if (field.type !== "submit") { return; }
            if (on) { field.setAttribute("aria-disabled", "true"); } else { field.removeAttribute("aria-disabled"); }
        });
    }
    document.addEventListener("submit", function (event) {
        var form = event.target;
        if (form.dataset.sent || (form.dataset.confirm && !window.confirm(form.dataset.confirm))) {
            event.preventDefault();
            return;
        }
        // The attribute, not form.method: a field called "method" (the History's filter) would stand in for it.
        if ((form.getAttribute("method") || "").toLowerCase() !== "post") { return; }
        hold(form, true);
        // The other listeners may still refuse it (the demo sends nothing).
        setTimeout(function () { if (event.defaultPrevented) { hold(form, false); } }, 0);
        setTimeout(hold, HOLD_MS, form, false);
    });
    window.addEventListener("pageshow", function (event) {
        if (event.persisted) {
            document.querySelectorAll("form[data-sent]").forEach(function (form) { hold(form, false); });
        }
    });
})();
