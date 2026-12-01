/* Şube sipariş ekranı: canlı doğrulama, taslak saklama, güvenli tekrar gönderim. */
(function () {
  "use strict";
  var NUM = /^\d+([.,]\d+)?$/;
  function store(fn) { try { return fn(window.localStorage); } catch (e) { return null; } }
  function draftKey(branch) { return "manav-taslak-" + branch; }

  function validate(raw, isInt, unit) {
    var s = (raw || "").replace(/\s+/g, "");
    if (s === "") return "";
    if (s.charAt(0) === "-") return "Miktar negatif olamaz.";
    if (s.charAt(0) === "+") s = s.slice(1);
    if (!NUM.test(s)) return "Geçerli bir miktar girin (ör. 2 veya 1,5).";
    var parts = s.replace(",", ".").split(".");
    var v = parseFloat(s.replace(",", "."));
    if (isInt && parts.length > 1 && /[1-9]/.test(parts[1])) return "“" + unit + "” için tam sayı girin.";
    if (parts.length > 1 && parts[1].replace(/0+$/, "").length > 3) return "En fazla 3 ondalık basamak girin.";
    if (v > 9999) return "Miktar çok büyük (en fazla 9999).";
    return "";
  }

  // --- Sipariş formu ---
  var form = document.getElementById("order-form");
  if (form) {
    var branch = form.dataset.branch;
    var inputs = Array.prototype.slice.call(form.querySelectorAll(".qty input"));
    var dateInput = document.getElementById("delivery_date");
    var note = document.getElementById("note");
    var keyInput = document.getElementById("idem-key");
    var countEl = document.getElementById("secili-sayi");
    var chips = Array.prototype.slice.call(form.querySelectorAll(".chip"));

    function isPositive(v) { var n = parseFloat((v || "").replace(",", ".")); return !isNaN(n) && n > 0; }
    function refreshRow(inp, showError) {
      var row = inp.closest(".prow");
      var err = document.getElementById("err_" + inp.id.slice(2));
      var msg = validate(inp.value, inp.dataset.int === "1", inp.dataset.unit);
      row.classList.toggle("filled", !msg && isPositive(inp.value));
      if (showError || !msg) {
        err.textContent = msg; err.hidden = !msg;
        row.classList.toggle("has-error", !!msg);
        if (msg) inp.setAttribute("aria-invalid", "true"); else inp.removeAttribute("aria-invalid");
      }
      // Gram yerine kg yazılmış olabilir (ör. "500"): engellemeden uyar.
      var warn = row.querySelector(".big-warn");
      var val = parseFloat((inp.value || "").replace(",", "."));
      var big = !msg && inp.dataset.unit === "kg" && val >= 50;
      if (big) {
        if (!warn) { warn = document.createElement("p"); warn.className = "flag-note big-warn"; row.appendChild(warn); }
        warn.textContent = inp.value + " kg doğru mu? Gram demek istediyseniz " + String(val / 1000).replace(".", ",") + " yazın.";
      } else if (warn) { warn.remove(); }
      return msg;
    }
    function refreshCount() {
      countEl.textContent = inputs.filter(function (i) { return !validate(i.value, i.dataset.int === "1", i.dataset.unit) && isPositive(i.value); }).length;
    }
    function refreshChips() {
      chips.forEach(function (c) { c.classList.toggle("is-on", c.dataset.date === dateInput.value); });
      var out = document.getElementById("secilen-tarih"), v = dateInput.value;
      if (out) {
        try { out.textContent = v ? "Seçilen: " + new Date(v + "T12:00:00").toLocaleDateString("tr-TR", { day: "numeric", month: "long", year: "numeric", weekday: "long" }) : ""; }
        catch (e) { out.textContent = ""; }
      }
    }
    function saveDraft() {
      var data = { key: keyInput.value, date: dateInput.value, note: note ? note.value : "", q: {} };
      inputs.forEach(function (i) { if (i.value) data.q[i.name] = i.value; });
      store(function (ls) { ls.setItem(draftKey(branch), JSON.stringify(data)); });
    }

    // Kaydedilmemiş taslağı geri yükle (aynı gönderim anahtarıyla: bağlantı koptuysa çift sipariş olmaz).
    if (form.dataset.restore === "1") {
      var saved = store(function (ls) { return JSON.parse(ls.getItem(draftKey(branch)) || "null"); });
      if (saved && saved.q && Object.keys(saved.q).length) {
        inputs.forEach(function (i) { if (saved.q[i.name]) i.value = saved.q[i.name]; });
        if (saved.date) dateInput.value = saved.date;
        if (note && saved.note) note.value = saved.note;
        if (saved.key) keyInput.value = saved.key;
        document.getElementById("draft-restored").hidden = false;
      }
    } else {
      saveDraft();
    }
    var clearBtn = document.getElementById("draft-clear");
    if (clearBtn) clearBtn.addEventListener("click", function () {
      store(function (ls) { ls.removeItem(draftKey(branch)); });
      window.location.href = form.action;
    });

    inputs.forEach(function (inp) {
      refreshRow(inp, false);
      inp.addEventListener("input", function () { refreshRow(inp, false); refreshCount(); saveDraft(); });
      inp.addEventListener("blur", function () { refreshRow(inp, true); });
      inp.addEventListener("keydown", function (e) {
        if (e.key === "Enter") { e.preventDefault(); var n = inputs[inputs.indexOf(inp) + 1]; if (n) n.focus(); }
      });
    });
    chips.forEach(function (c) { c.addEventListener("click", function () { dateInput.value = c.dataset.date; refreshChips(); clearDateError(); saveDraft(); }); });
    function clearDateError() { var e = document.getElementById("date-err"); e.hidden = true; dateInput.closest(".card").classList.remove("has-error"); }
    dateInput.addEventListener("change", function () { refreshChips(); clearDateError(); saveDraft(); });
    if (note) note.addEventListener("input", saveDraft);
    refreshChips(); refreshCount();

    var search = document.getElementById("urun-ara");
    if (search) search.addEventListener("input", function () {
      var q = search.value.toLocaleLowerCase("tr").trim(), any = false;
      inputs.forEach(function (i) {
        var row = i.closest(".prow"); var show = !q || row.dataset.name.indexOf(q) !== -1 || i.dataset.label.toLocaleLowerCase("tr").indexOf(q) !== -1;
        row.hidden = !show; if (show) any = true;
      });
      document.getElementById("ara-bos").hidden = any;
    });

    form.addEventListener("submit", function (e) {
      var firstBad = null;
      inputs.forEach(function (i) { if (refreshRow(i, true) && !firstBad) firstBad = i; });
      var dateErr = document.getElementById("date-err");
      if (!dateInput.value) { dateErr.textContent = "Teslim tarihini seçin."; dateErr.hidden = false; dateInput.closest(".card").classList.add("has-error"); firstBad = firstBad || dateInput; }
      if (!firstBad && countEl.textContent === "0") {
        e.preventDefault();
        var box = document.getElementById("genel-hata");
        if (!box) { box = document.createElement("div"); box.id = "genel-hata"; box.className = "alert alert-error"; box.setAttribute("role", "alert"); form.insertBefore(box, form.querySelector(".date-card")); }
        box.innerHTML = "<p>En az bir ürün için miktar girin.</p>"; box.scrollIntoView({ block: "center" });
        return;
      }
      if (firstBad) {
        e.preventDefault();
        if (search) { search.value = ""; search.dispatchEvent(new Event("input")); }
        if (firstBad === dateInput) { dateInput.closest(".card").scrollIntoView({ block: "center" }); }
        else { firstBad.focus(); firstBad.scrollIntoView({ block: "center" }); }
      }
    });
  }

  // --- Kontrol ekranı: tek dokunuşta gönder, kopan bağlantıda güvenle tekrar dene ---
  var review = document.getElementById("review-form");
  if (review) {
    var btn = document.getElementById("gonder-btn");
    var errBox = document.getElementById("gonder-hata");
    var inFlight = false;
    review.addEventListener("submit", function (e) {
      var submitter = e.submitter;
      if (!submitter || submitter.value !== "submit" || !window.fetch) return;
      e.preventDefault();
      if (inFlight) return;
      inFlight = true;
      btn.disabled = true; btn.textContent = "Gönderiliyor…"; errBox.hidden = true;
      var fd = new FormData(review); fd.set("step", "submit");
      fetch(review.action, { method: "POST", body: fd, credentials: "same-origin", headers: { "Accept": "application/json" } })
        .then(function (r) {
          if (r.status === 400) { // Doğrulama hatası: sunucunun hata sayfasını göster.
            var h = document.createElement("input"); h.type = "hidden"; h.name = "step"; h.value = "submit"; review.appendChild(h);
            inFlight = false; review.submit(); return null;
          }
          if (!r.ok) throw new Error("http " + r.status);
          return r.json();
        })
        .then(function (data) { if (data && data.ok) window.location.assign(data.redirect); })
        .catch(function () {
          inFlight = false; btn.disabled = false; btn.textContent = "Tekrar dene"; errBox.hidden = false;
        });
    });
  }

  // --- Onay ekranı: taslağı temizle ---
  var conf = document.querySelector("[data-clear-draft]");
  if (conf && conf.dataset.clearDraft) {
    store(function (ls) { ls.removeItem(draftKey(conf.dataset.clearDraft)); });
  }
})();
