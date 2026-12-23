/* Questify front end. No dependencies; each block runs only if its markup exists. */
(() => {
  "use strict";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  /* Navigation: dropdown groups and the mobile menu */
  const menuBtn = $(".menu-btn");
  const groups = $$(".has-menu");
  const setGroup = (group, open) => {
    group.classList.toggle("open", open);
    $(".menu-top", group).setAttribute("aria-expanded", String(open));
  };
  const closeGroups = (except) => groups.forEach((g) => { if (g !== except) setGroup(g, false); });
  groups.forEach((group) => {
    const top = $(".menu-top", group);
    top.addEventListener("click", () => {
      closeGroups(group);
      setGroup(group, !group.classList.contains("open"));
    });
    group.addEventListener("focusout", (e) => {
      if (e.relatedTarget && !group.contains(e.relatedTarget)) setGroup(group, false);
    });
    /* A link to an anchor on the same page does not reload, so close by hand. */
    $$("a", group).forEach((a) => a.addEventListener("click", () => setGroup(group, false)));
  });
  document.addEventListener("click", (e) => { if (!e.target.closest(".has-menu")) closeGroups(); });
  const nav = $("#site-nav");
  const setOpen = (open) => {
    nav.classList.toggle("open", open);
    menuBtn.setAttribute("aria-expanded", String(open));
  };
  if (menuBtn) menuBtn.addEventListener("click", () => setOpen(!nav.classList.contains("open")));
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const openGroup = groups.find((g) => g.classList.contains("open"));
    if (openGroup) {
      setGroup(openGroup, false);
      $(".menu-top", openGroup).focus();
    } else if (menuBtn && nav.classList.contains("open")) {
      setOpen(false);
      menuBtn.focus();
    }
  });

  /* Cookie notice: shown only when JavaScript can remember that it was dismissed */
  const notice = $("[data-cookie-notice]");
  if (notice) {
    notice.hidden = false;
    document.documentElement.classList.add("has-cookie");
    $("[data-cookie-ok]", notice).addEventListener("click", () => {
      const secure = location.protocol === "https:" ? "; Secure" : "";
      document.cookie = `cookie_notice=1; Max-Age=31536000; Path=/; SameSite=Lax${secure}`;
      notice.hidden = true;
      document.documentElement.classList.remove("has-cookie");
      $("#content").focus({ preventScroll: true });
    });
  }

  /* Bot check: true (with a message) while the Turnstile widget has no token yet */
  const botPending = (form) => {
    const widget = $(".cf-turnstile", form);
    if (!widget) return false;
    const token = $("[name=cf-turnstile-response]", form);
    const pending = !token || !token.value;
    $(".bot-wait", form).hidden = !pending;
    return pending;
  };
  /* Turnstile is never narrower than 300px, so shrink it to the fields on small phones. */
  const fitBotCheck = () => {
    document.querySelectorAll(".cf-turnstile").forEach((widget) => {
      const scale = Math.min(1, widget.parentElement.clientWidth / 300);
      widget.style.width = scale < 1 ? "300px" : "";
      widget.style.transform = scale < 1 ? `scale(${scale})` : "";
      widget.style.transformOrigin = "top left";
    });
  };
  fitBotCheck();
  window.addEventListener("resize", fitBotCheck);
  /* Admin: keys can be saved only after the widget, drawn with the new site key, passes. */
  const setup = document.querySelector("[data-turnstile-setup]");
  if (setup) {
    const box = setup.querySelector("[data-turnstile-box]");
    const save = setup.querySelector("[data-turnstile-save]");
    const note = setup.querySelector("[data-turnstile-note]");
    let widgetId = null;
    const clear = () => {
      if (widgetId !== null) window.turnstile.remove(widgetId);
      widgetId = null;
      save.disabled = true;
      note.textContent = "";
    };
    setup.querySelector("[name=site_key]").addEventListener("input", clear);
    setup.querySelector("[data-turnstile-test]").addEventListener("click", () => {
      const sitekey = setup.querySelector("[name=site_key]").value.trim();
      clear();
      if (!sitekey) { note.textContent = "Enter the site key first."; return; }
      if (!window.turnstile) { note.textContent = "Cloudflare has not loaded yet. Try again in a moment."; return; }
      const fail = () => {
        save.disabled = true;
        note.textContent = "Cloudflare rejected the site key. Check it, and the widget's hostnames.";
      };
      try {
        widgetId = window.turnstile.render(box, {
          sitekey,
          size: "flexible",
          callback: () => { save.disabled = false; note.textContent = "The site key works. Now save."; },
          "error-callback": () => { fail(); return true; },
          "expired-callback": () => { save.disabled = true; },
        });
      } catch (error) { fail(); }
    });
  }

  /* A token works once, so a page restored with Back needs a fresh one. */
  window.addEventListener("pageshow", (e) => {
    if (e.persisted && window.turnstile && $(".cf-turnstile")) window.turnstile.reset();
  });

  /* An eye button inside every password box. Added here, so it never shows without JavaScript. */
  const icon = (paths) =>
    '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    paths + "</svg>";
  const EYE = icon('<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>');
  const EYE_OFF = icon(
    '<path d="M9.9 5.2A10.9 10.9 0 0 1 12 5c6.4 0 10 7 10 7a17.6 17.6 0 0 1-3.2 4.1M6.6 6.6C3.8 8.4 2 12 2 12s3.6 7 10 7a10 10 0 0 0 5.4-1.6"/>' +
    '<path d="M9.9 9.9a3 3 0 0 0 4.2 4.2M3 3l18 18"/>'
  );
  $$('input[type="password"]').forEach((field) => {
    /* The button sits inside the same <label>, so pin the box's own name first. */
    const label = field.closest("label");
    if (label) field.setAttribute("aria-label", label.textContent.trim());
    const box = document.createElement("span");
    box.className = "password-box";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "password-eye";
    const paint = () => {
      const shown = field.type === "text";
      button.innerHTML = shown ? EYE_OFF : EYE;
      button.title = shown ? "Hide password" : "Show password";
      button.setAttribute("aria-label", button.title);
    };
    button.addEventListener("click", () => {
      field.type = field.type === "password" ? "text" : "password";
      paint();
    });
    field.before(box);
    box.append(field, button);
    paint();
  });

  /* Short forms: ignore a second submit */
  $$("[data-once]").forEach((form) => {
    form.addEventListener("submit", (e) => {
      if (form.dataset.sending || botPending(form)) { e.preventDefault(); return; }
      form.dataset.sending = "true";
    });
  });
  window.addEventListener("pageshow", () => $$("[data-once]").forEach((f) => { delete f.dataset.sending; }));

  /* Library title filter */
  const finder = $("[data-filter-sets]");
  if (finder) {
    finder.addEventListener("input", () => {
      const term = finder.value.trim().toLowerCase();
      let shown = 0;
      $$("[data-title]").forEach((item) => {
        item.hidden = !item.dataset.title.includes(term);
        if (!item.hidden) shown += 1;
      });
      $("[data-filter-empty]").hidden = shown > 0;
    });
  }

  /* Copy the study set link */
  const copyBtn = $("[data-copy-link]");
  if (copyBtn) {
    copyBtn.addEventListener("click", async () => {
      const status = $("[data-copy-status]");
      try {
        await navigator.clipboard.writeText(location.href);
        status.textContent = "Link copied";
      } catch (err) {
        status.textContent = "Copy the address from your browser's address bar";
      }
    });
  }

  /* Questions: the home page sample and the quiz */
  const questions = $$("[data-question]");
  const quiz = $("[data-quiz]");

  const updateScore = () => {
    if (!quiz) return;
    let right = 0;
    let done = 0;
    questions.forEach((q) => {
      const link = $(`[data-map="${q.id}"]`, quiz);
      const checked = q.classList.contains("checked");
      const correct = checked && q.dataset.correct === "true";
      if (checked) done += 1;
      if (correct) right += 1;
      link.className = checked ? (correct ? "good" : "bad") : "";
      const state = checked ? (correct ? "correct" : "incorrect") : "not answered";
      link.setAttribute("aria-label", `Question ${link.textContent.trim()}, ${state}`);
    });
    const total = questions.length;
    $("[data-score]", quiz).textContent = `${right} / ${total}`;
    let note = `${done} of ${total} checked.`;
    if (done === 0) note = "No answers checked yet.";
    if (done === total) note = `Finished: ${Math.round((right / total) * 100)}% correct.`;
    $("[data-score-note]", quiz).textContent = note;
    $("[data-retry-missed]", quiz).hidden = done === right;
  };

  const resetQuestion = (q) => {
    q.reset();
    q.classList.remove("checked");
    delete q.dataset.correct;
    $$("input", q).forEach((i) => { i.disabled = false; });
    $$(".option", q).forEach((o) => o.classList.remove("is-right", "is-wrong"));
    $$(".verdict-tag", q).forEach((t) => { if (t.dataset.original !== undefined) t.textContent = t.dataset.original; });
    const result = $("[data-result]", q);
    result.textContent = "";
    result.className = "result";
    $("[data-check]", q).hidden = false;
    $("[data-again]", q).hidden = true;
  };

  questions.forEach((q) => {
    q.addEventListener("submit", (e) => {
      e.preventDefault();
      if (q.classList.contains("checked")) return;
      const picked = $("input:checked", q);
      const result = $("[data-result]", q);
      if (!picked) {
        result.textContent = "Choose an option first.";
        result.className = "result bad";
        return;
      }
      const answer = Number(q.dataset.answer);
      const correct = Number(picked.value) === answer;
      q.dataset.correct = String(correct);
      q.classList.add("checked");
      $$(".option", q).forEach((option, i) => {
        const tag = $(".verdict-tag", option);
        tag.dataset.original = tag.textContent;
        const chosen = Number(picked.value) === i;
        if (i === answer) {
          option.classList.add("is-right");
          tag.textContent = chosen ? "Your answer, correct" : "Correct answer";
        } else if (chosen) {
          option.classList.add("is-wrong");
          tag.textContent = "Your answer, incorrect";
        }
      });
      $$("input", q).forEach((i) => { i.disabled = true; });
      result.textContent = correct ? "Correct." : `Not quite. The answer is ${"ABCD"[answer]}.`;
      result.className = `result ${correct ? "good" : "bad"}`;
      $("[data-check]", q).hidden = true;
      const again = $("[data-again]", q);
      again.hidden = false;
      again.focus({ preventScroll: true });
      updateScore();
    });
    $("[data-again]", q).addEventListener("click", () => {
      resetQuestion(q);
      $("input", q).focus();
      updateScore();
    });
  });

  if (quiz) {
    const retry = (list) => {
      if (!list.length) return;
      list.forEach(resetQuestion);
      updateScore();
      list[0].scrollIntoView();
      $("input", list[0]).focus({ preventScroll: true });
    };
    questions.forEach(resetQuestion); /* browsers may restore radios on reload */
    $("[data-retry-all]", quiz).addEventListener("click", () => retry(questions));
    $("[data-retry-missed]", quiz).addEventListener("click", () =>
      retry(questions.filter((q) => q.dataset.correct === "false")));
    updateScore();
  }

  /* Flashcards */
  const deck = $("[data-deck]");
  if (deck) {
    const cards = JSON.parse($("#cards-data").textContent).map((c, id) => ({ ...c, id }));
    const key = `questify:cards:${deck.dataset.deck}`;
    let marks = {};
    try { marks = JSON.parse(localStorage.getItem(key)) || {}; } catch (err) { /* storage unavailable */ }
    const save = () => { try { localStorage.setItem(key, JSON.stringify(marks)); } catch (err) { /* ignore */ } };

    let order = cards.slice();
    let index = 0;
    let onlyUnknown = false;
    const card = $("[data-card]", deck);
    const announce = $("[data-announce]", deck);
    const filterBtn = $("[data-filter]", deck);

    const flip = (on) => {
      const c = order[index];
      if (!c) return;
      card.classList.toggle("flipped", on);
      $(".face-front", card).setAttribute("aria-hidden", String(on));
      $(".face-back", card).setAttribute("aria-hidden", String(!on));
      announce.textContent = on ? `Answer: ${c.back}` : c.front;
    };

    const tally = () => {
      const values = cards.map((c) => marks[c.id]);
      const known = values.filter((v) => v === "known").length;
      const learning = values.filter((v) => v === "learning").length;
      $("[data-tally]", deck).textContent = `${known} known, ${learning} still learning`;
      $(".meter .known", deck).style.width = `${(known / cards.length) * 100}%`;
      $(".meter .learning", deck).style.width = `${(learning / cards.length) * 100}%`;
    };

    const show = () => {
      const c = order[index];
      /* Reset to the front without animating, so the next answer never flashes. */
      const inner = $(".card-inner", card);
      inner.style.transition = "none";
      card.classList.remove("flipped");
      void inner.offsetWidth;
      inner.style.transition = "";
      $(".face-front", card).setAttribute("aria-hidden", "false");
      $(".face-back", card).setAttribute("aria-hidden", "true");

      const hint = $("[data-hint]", deck);
      const hintBtn = $("[data-hint-btn]", deck);
      hint.hidden = true;
      hint.textContent = c && c.hint ? c.hint : "";
      hintBtn.hidden = !(c && c.hint);
      $("[data-topic]", deck).textContent = c ? c.topic || "" : "";
      $("[data-front]", deck).textContent = c ? c.front : "You have marked every card as known.";
      $("[data-back]", deck).textContent = c ? c.back : "";
      $("[data-position]", deck).textContent = c ? `Card ${index + 1} of ${order.length}` : "Deck complete";
      $$("[data-mark]", deck).forEach((b) => {
        b.disabled = !c;
        b.setAttribute("aria-pressed", String(!!c && marks[c.id] === b.dataset.mark));
      });
      $("[data-prev]", deck).disabled = order.length < 2;
      $("[data-next]", deck).disabled = order.length < 2;
      announce.textContent = c ? c.front : "You have marked every card as known.";
      tally();
    };

    const move = (step) => {
      if (!order.length) return;
      index = (index + step + order.length) % order.length;
      show();
    };

    const mark = (value) => {
      const c = order[index];
      if (!c) return;
      marks[c.id] = value;
      save();
      if (onlyUnknown && value === "known") {
        order.splice(index, 1);
        if (index >= order.length) index = 0;
        show();
      } else {
        move(1);
      }
    };

    const rebuild = () => {
      order = onlyUnknown ? cards.filter((c) => marks[c.id] !== "known") : cards.slice();
      index = 0;
      filterBtn.setAttribute("aria-pressed", String(onlyUnknown));
      filterBtn.textContent = onlyUnknown ? "Study all cards" : "Study only cards I don't know yet";
      show();
    };

    card.addEventListener("click", () => flip(!card.classList.contains("flipped")));
    $("[data-hint-btn]", deck).addEventListener("click", (e) => {
      e.currentTarget.hidden = true;
      $("[data-hint]", deck).hidden = false;
      announce.textContent = `Hint: ${order[index].hint}`;
    });
    $("[data-prev]", deck).addEventListener("click", () => move(-1));
    $("[data-next]", deck).addEventListener("click", () => move(1));
    $$("[data-mark]", deck).forEach((b) => b.addEventListener("click", () => mark(b.dataset.mark)));
    $("[data-shuffle]", deck).addEventListener("click", () => {
      for (let i = order.length - 1; i > 0; i -= 1) {
        const j = Math.floor(Math.random() * (i + 1));
        [order[i], order[j]] = [order[j], order[i]];
      }
      index = 0;
      show();
      announce.textContent = "Deck shuffled.";
    });
    filterBtn.addEventListener("click", () => { onlyUnknown = !onlyUnknown; rebuild(); });
    $("[data-reset]", deck).addEventListener("click", () => { marks = {}; save(); rebuild(); });

    document.addEventListener("keydown", (e) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.target.closest("input, textarea, select")) return;
      /* Space and Enter keep their normal job on other buttons and links. */
      const onControl = e.target.closest("button, a, summary");
      if (e.key === " " && (!onControl || onControl === card)) {
        e.preventDefault();
        if (!e.repeat) flip(!card.classList.contains("flipped"));
      } else if (e.key === "ArrowRight") { e.preventDefault(); move(1); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); move(-1); }
      else if (e.key.toLowerCase() === "k") mark("known");
      else if (e.key.toLowerCase() === "l") mark("learning");
    });
    /* Stop the button's own space-bar click from flipping a second time. */
    card.addEventListener("keyup", (e) => { if (e.key === " ") e.preventDefault(); });

    show();
  }

  /* Slow generation forms: one submit, elapsed time, no invented percentage */
  const startBusy = (form) => {
    form.dataset.sending = "true";
    const busy = $("[data-busy]", form);
    const button = $("[data-submit]", form);
    busy.hidden = false;
    button.disabled = true;
    button.dataset.label = button.textContent;
    button.textContent = "Generating";
    const start = Date.now();
    form.timer = setInterval(() => {
      $("[data-elapsed]", busy).textContent = Math.round((Date.now() - start) / 1000);
    }, 1000);
    busy.scrollIntoView({ block: "nearest" });
  };
  const stopBusy = (form) => {
    if (form.dataset.sending !== "true") return;
    delete form.dataset.sending;
    clearInterval(form.timer);
    $("[data-busy]", form).hidden = true;
    const button = $("[data-submit]", form);
    button.disabled = false;
    button.textContent = button.dataset.label;
  };
  /* Coming back with the Back button restores the page as it was left. */
  window.addEventListener("pageshow", () => $$("[data-upload], [data-generate]").forEach(stopBusy));

  $$("[data-generate]").forEach((form) => {
    form.addEventListener("submit", (e) => {
      if (form.dataset.sending) { e.preventDefault(); return; }
      startBusy(form);
    });
  });

  /* Upload */
  const form = $("[data-upload]");
  if (form) {
    const input = $("input[type=file]", form);
    const textarea = $("textarea", form);
    const drop = $("[data-drop]", form);
    const chosen = $("[data-chosen]", form);
    const errorBox = $("[data-form-error]");
    const tabs = $$("[role=tab]", form);
    const maxMb = Number(form.dataset.maxMb) || 20;
    let source = "file";

    const showError = (message) => {
      errorBox.hidden = !message;
      $("p", errorBox).textContent = message;
      if (message) errorBox.scrollIntoView({ block: "center" });
    };

    const fileProblem = (file) => {
      if (!/\.(pdf|pptx|docx|txt|md)$/i.test(file.name)) return "That file type is not supported. Use PDF, PPTX, DOCX, TXT or MD.";
      if (file.size > maxMb * 1024 * 1024) return `That file is larger than ${maxMb} MB. Choose a smaller file or paste the key text.`;
      if (file.size === 0) return "That file is empty. Choose another one.";
      return "";
    };

    const showFile = () => {
      const file = input.files[0];
      chosen.hidden = !file;
      if (!file) return;
      const problem = fileProblem(file);
      if (problem) {
        input.value = "";
        chosen.hidden = true;
        showError(problem);
        return;
      }
      const size = file.size < 1048576 ? `${Math.max(1, Math.round(file.size / 1024))} KB` : `${(file.size / 1048576).toFixed(1)} MB`;
      $("span", chosen).textContent = `Selected: ${file.name} (${size})`;
      showError("");
    };

    /* Only the visible source is submitted: the other control is disabled. */
    const selectSource = (name) => {
      source = name;
      tabs.forEach((tab) => {
        const on = tab.id === `tab-${name}`;
        tab.setAttribute("aria-selected", String(on));
        tab.tabIndex = on ? 0 : -1;
        $(`#${tab.getAttribute("aria-controls")}`).hidden = !on;
      });
      input.disabled = name !== "file";
      textarea.disabled = name !== "text";
    };
    tabs.forEach((tab, i) => {
      tab.addEventListener("click", () => selectSource(tab.id.slice(4)));
      tab.addEventListener("keydown", (e) => {
        if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
        const next = tabs[(i + 1) % tabs.length];
        selectSource(next.id.slice(4));
        next.focus();
      });
    });
    selectSource(textarea.value.trim() ? "text" : "file");

    input.addEventListener("change", showFile);
    $("[data-clear]", form).addEventListener("click", () => { input.value = ""; showFile(); input.focus(); });

    ["dragenter", "dragover"].forEach((type) => drop.addEventListener(type, (e) => {
      e.preventDefault();
      drop.classList.add("over");
    }));
    ["dragleave", "drop"].forEach((type) => drop.addEventListener(type, () => drop.classList.remove("over")));
    drop.addEventListener("drop", (e) => {
      e.preventDefault();
      if (!e.dataTransfer.files.length) return;
      const transfer = new DataTransfer();
      transfer.items.add(e.dataTransfer.files[0]);
      input.files = transfer.files;
      showFile();
    });
    /* A file dropped just outside the zone should not replace the page. */
    ["dragover", "drop"].forEach((type) => window.addEventListener(type, (e) => e.preventDefault()));

    const syncCounts = () => {
      const mode = $("input[name=mode]:checked", form).value;
      $$("[data-for]", form).forEach((set) => { set.hidden = mode !== "both" && mode !== set.dataset.for; });
    };
    $$("input[name=mode]", form).forEach((r) => r.addEventListener("change", syncCounts));
    syncCounts();

    form.addEventListener("submit", (e) => {
      if (form.dataset.sending) { e.preventDefault(); return; }
      let problem = "";
      if (source === "file") {
        problem = input.files[0] ? fileProblem(input.files[0]) : "Choose a file, or switch to Paste text.";
      } else if (!textarea.value.trim()) {
        problem = "Paste some text first, or switch to Upload a file.";
      }
      if (problem) { e.preventDefault(); showError(problem); return; }
      showError("");
      if (botPending(form)) { e.preventDefault(); return; }
      startBusy(form);
    });
  }
})();
