// Settings -> Accounts.
// Used to be inline in the template settings/accounts.html; moved with its logic unchanged (CSP).

/* The tree locks while a group is chosen - ticking something that will
   not be saved would confuse. Without the script it stays unlocked and the switch decides. */
document.querySelectorAll("form.account-permissions").forEach(function (form) {
    var tree = form.querySelector(".permissions-tree");
    var anonymise = form.querySelector('input[name="anonymise"]');
    function update() {
        var custom = form.querySelector('input[name="mode"]:checked');
        var locked = !(custom && custom.value === "custom");
        tree.classList.toggle("locked", locked);
        tree.querySelectorAll("input").forEach(function (i) { i.disabled = locked; });
        anonymise.disabled = locked;
    }
    form.querySelectorAll('input[name="mode"]').forEach(function (r) {
        r.addEventListener("change", update);
    });
    update();
});

/* The accounts not to be signed out: the card names the ones ticked in the window at once, because its own button saves them
   too - the window's cross only closes it. */
(function () {
    var line = document.querySelector(".chosen-names");
    var boxes = Array.from(document.querySelectorAll('#modal-keep-signed-in input[name="keep_signed_in"]'));
    boxes.forEach(function (box) {
        box.addEventListener("change", function () {
            var names = boxes.filter(function (b) { return b.checked; }).map(function (b) { return b.parentNode.textContent.trim(); });
            line.textContent = (names.slice(0, 5).join(", ") || line.dataset.nobody) + (names.length > 5 ? " +" + (names.length - 5) : "");
        });
    });
})();
