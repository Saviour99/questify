/* Admin dashboard: menu drawer, user menu and "are you sure" dialog. */
(() => {
  const side = document.getElementById("adm-side");
  const burger = document.querySelector(".adm-burger");
  const shade = document.querySelector(".adm-shade");
  const setSide = (open) => {
    side.classList.toggle("open", open);
    shade.hidden = !open;
    burger.setAttribute("aria-expanded", String(open));
    if (open) side.querySelector("a").focus();
  };
  burger.addEventListener("click", () => setSide(!side.classList.contains("open")));
  shade.addEventListener("click", () => setSide(false));

  const user = document.querySelector(".adm-user");
  document.addEventListener("click", (event) => {
    if (!user.contains(event.target)) user.open = false;
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    user.open = false;
    if (side.classList.contains("open")) { setSide(false); burger.focus(); }
  });

  const dialog = document.querySelector(".adm-dialog");
  let pending = null;
  document.addEventListener("submit", (event) => {
    const form = event.target;
    const question = form.dataset.confirm;
    if (!question) return;
    event.preventDefault();
    if (!dialog.showModal) {
      if (window.confirm(question)) form.submit();
      return;
    }
    pending = form;
    dialog.querySelector("[data-dialog-text]").textContent = question;
    dialog.showModal();
  });
  dialog.querySelector("[data-dialog-cancel]").addEventListener("click", () => dialog.close());
  /* form.submit() skips the listener above, and the clicked button's name, so
     forms that confirm carry their action in a hidden field. */
  dialog.querySelector("[data-dialog-ok]").addEventListener("click", () => {
    if (pending) pending.submit();
    dialog.close();
  });
})();
