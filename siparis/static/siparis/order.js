/* Şube sipariş ekranı: canlı doğrulama, taslak saklama, güvenli tekrar gönderim. */
(function () {
  "use strict";
  var NUM = /^\d+([.,]\d+)?$/;
  function store(fn) { try { return fn(window.localStorage); } catch (e) { return null; } }
  function draftKey(branch) { return "manav-taslak-" + branch; }
  // Son gönderilen siparişin anahtarı: geri tuşuyla dönülen eski sayfa "gönderilmemiş" gibi görünmesin.
  function sentKey(branch) { return "manav-gonderildi-" + branch; }
  function alreadySent(branch, key) { return !!key && store(function (ls) { return ls.getItem(sentKey(branch)); }) === key; }
  // Aramada Türkçe harfsiz yazım da bulunsun: "sogan" → Soğan, "cilek" → Çilek.
  function fold(s) {
    s = (s || "").toLocaleLowerCase("tr");
    if (s.normalize) s = s.normalize("NFD").replace(/[̀-ͯ]/g, "");
    return s.replace(/ı/g, "i").trim();
  }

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
  if (form) (function () {
    var branch = form.dataset.branch;
    var keyInput = document.getElementById("idem-key");
    // Geri tuşuyla dönülen, zaten gönderilmiş bir siparişin formu: temiz bir formla değiştir.
    if (alreadySent(branch, keyInput.value)) { window.location.replace(form.action); return; }
    window.addEventListener("pageshow", function (e) {
      if (e.persisted && alreadySent(branch, keyInput.value)) window.location.replace(form.action);
    });
    // Sayfa dün açık bırakıldıysa "Bugün/Yarın" düğmeleri eski günü gösterir: gün değişmişse
    // yazılanları sakla ve sayfayı yenile (taslak geri gelir, düğmeler bugüne göre olur).
    function dayChanged() {
      var today = form.dataset.bugun;
      try { return !!today && new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Istanbul" }) !== today; }
      catch (e) { return false; }
    }
    function reloadIfNewDay() {
      if (document.visibilityState !== "hidden" && dayChanged()) { saveDraft(); window.location.replace(form.action); }
    }
    document.addEventListener("visibilitychange", reloadIfNewDay);
    window.addEventListener("pageshow", function (e) { if (e.persisted) reloadIfNewDay(); });
    var inputs = Array.prototype.slice.call(form.querySelectorAll(".qty input"));
    var dateInput = document.getElementById("delivery_date");
    var note = document.getElementById("note");
    var countEl = document.getElementById("secili-sayi");
    var chips = Array.prototype.slice.call(form.querySelectorAll(".chip"));

    function isPositive(v) { var n = parseFloat((v || "").replace(",", ".")); return !isNaN(n) && n > 0; }
    function visibleInputs() { return inputs.filter(function (i) { return !i.closest(".prow").hidden; }); }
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
        // Gram tam sayıya yuvarlanır: öneri de girilebilir bir değer olsun (0,06409999… değil 0,064).
        warn.textContent = inp.value + " kg doğru mu? Gram demek istediyseniz " + String(Math.round(val) / 1000).replace(".", ",") + " yazın.";
      } else if (warn) { warn.remove(); }
      return msg;
    }
    function refreshCount() {
      countEl.textContent = inputs.filter(function (i) { return !validate(i.value, i.dataset.int === "1", i.dataset.unit) && isPositive(i.value); }).length;
    }
    function refreshChips() {
      chips.forEach(function (c) {
        var on = c.dataset.date === dateInput.value;
        c.classList.toggle("is-on", on); c.setAttribute("aria-pressed", on ? "true" : "false");
      });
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
      if (saved && alreadySent(branch, saved.key)) { store(function (ls) { ls.removeItem(draftKey(branch)); }); saved = null; }
      if (saved && saved.q && Object.keys(saved.q).length) {
        inputs.forEach(function (i) { if (saved.q[i.name]) i.value = saved.q[i.name]; });
        // Günü geçmiş bir taslak tarihi geri gelmesin; gün yeniden seçilsin.
        if (saved.date && saved.date >= dateInput.min) dateInput.value = saved.date;
        if (note && saved.note) note.value = saved.note;
        if (saved.key) keyInput.value = saved.key;
        document.getElementById("draft-restored").hidden = false;
      }
    } else if (form.dataset.repeat !== "1") {
      // "Son siparişi tekrarla" sayfası, kullanıcı bir şey değiştirene kadar yarım kalan taslağın üstüne yazmaz:
      // merakla basıp geri dönen, yazdıklarını kaybetmesin.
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
      // "İleri/Enter": aramada görünen bir sonraki ürüne geç; sonuncudaysa klavyeyi kapat.
      inp.addEventListener("keydown", function (e) {
        if (e.key !== "Enter") return;
        e.preventDefault();
        var vis = visibleInputs(), n = vis[vis.indexOf(inp) + 1];
        if (n) { n.focus(); return; }
        inp.blur();
        // Aramayla tek ürün bulunmuştu: aramayı temizle ki liste geri gelsin, girilen ürün görünür kalsın.
        var s = document.getElementById("urun-ara");
        if (s && s.value) {
          s.value = ""; s.dispatchEvent(new Event("input"));
          inp.closest(".prow").scrollIntoView({ block: "center" });
        }
      });
    });
    chips.forEach(function (c) { c.addEventListener("click", function () { dateInput.value = c.dataset.date; refreshChips(); clearDateError(); saveDraft(); }); });
    function clearDateError() { var e = document.getElementById("date-err"); e.hidden = true; dateInput.closest(".card").classList.remove("has-error"); }
    dateInput.addEventListener("change", function () { refreshChips(); clearDateError(); saveDraft(); });
    if (note) note.addEventListener("input", saveDraft);
    refreshChips(); refreshCount();

    var search = document.getElementById("urun-ara");
    if (search) {
      var folded = inputs.map(function (i) { return fold(i.dataset.label); });
      search.addEventListener("input", function () {
        var q = fold(search.value), any = false;
        inputs.forEach(function (i, idx) {
          var show = !q || folded[idx].indexOf(q) !== -1;
          i.closest(".prow").hidden = !show; if (show) any = true;
        });
        document.getElementById("ara-bos").hidden = any;
      });
      // Klavyedeki "Ara/Git" formu göndermesin: bulunan ilk ürünün miktar kutusuna geçsin.
      search.addEventListener("keydown", function (e) {
        if (e.key !== "Enter") return;
        e.preventDefault();
        var first = visibleInputs()[0];
        if (first) first.focus(); else search.blur();
      });
    }

    form.addEventListener("submit", function (e) {
      saveDraft();  // gönderilen hâli sakla (tekrar sayfasında değişiklik yapılmadan da)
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
  })();

  // --- Kontrol ekranı: tek dokunuşta gönder, kopan bağlantıda güvenle tekrar dene ---
  var review = document.getElementById("review-form");
  if (review) (function () {
    var rBranch = review.dataset.branch, rKey = review.elements.idempotency_key.value;
    var btn = document.getElementById("gonder-btn");
    var editBtn = review.querySelector('button[value="edit"]');
    var errBox = document.getElementById("gonder-hata");
    var inFlight = false;
    function busy(on) {
      inFlight = on; btn.disabled = on; if (editBtn) editBtn.disabled = on;
      btn.textContent = on ? "Gönderiliyor…" : (errBox.hidden ? "Siparişi gönder" : "Tekrar dene");
    }
    // Sipariş gönderildikten sonra geri tuşuyla bu sayfaya dönüldüyse: temiz bir forma geç.
    if (alreadySent(rBranch, rKey)) { window.location.replace(review.action); return; }
    window.addEventListener("pageshow", function (e) {
      if (!e.persisted) return;
      if (alreadySent(rBranch, rKey)) window.location.replace(review.action);
      else if (inFlight) busy(false);
    });
    // Sunucunun kendi sayfasını göster (doğrulama hatası, oturum düşmesi, süresi dolan sayfa).
    function plainSubmit() {
      var h = document.createElement("input"); h.type = "hidden"; h.name = "step"; h.value = "submit"; review.appendChild(h);
      inFlight = false; review.submit();
    }
    review.addEventListener("submit", function (e) {
      var submitter = e.submitter;
      if (!submitter || submitter.value !== "submit" || !window.fetch) return;
      e.preventDefault();
      if (inFlight) return;
      errBox.hidden = true; busy(true);
      var fd = new FormData(review); fd.set("step", "submit");
      // Zayıf bağlantıda istek asılı kalmasın: 25 sn sonra "Tekrar dene" çıkar (tekrar göndermek çift sipariş yapmaz).
      var ctrl = window.AbortController ? new AbortController() : null;
      var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 25000) : null;
      fetch(review.action, { method: "POST", body: fd, credentials: "same-origin", headers: { "Accept": "application/json" }, signal: ctrl ? ctrl.signal : undefined })
        .then(function (r) {
          clearTimeout(timer);
          if (r.ok && !r.redirected && /json/.test(r.headers.get("Content-Type") || "")) return r.json();
          if (r.status >= 500) throw new Error("http " + r.status);
          // 400 (liste değişti vb.), girişe yönlendirme (oturum düştü) ya da 403: "Tekrar dene" işe yaramaz.
          plainSubmit(); return null;
        })
        .then(function (data) { if (data && data.ok) window.location.replace(data.redirect); })
        .catch(function () {
          clearTimeout(timer);
          errBox.hidden = false; busy(false);
        });
    });
  })();

  // --- Onay ekranı: gönderilen siparişin taslağını temizle, anahtarını hatırla ---
  var conf = document.querySelector("[data-clear-draft]");
  if (conf && conf.dataset.clearDraft) {
    var cBranch = conf.dataset.clearDraft, cKey = conf.dataset.sentKey;
    // Yalnızca bu siparişin taslağı silinir: geri tuşuyla bu ekrana dönen, yarım bıraktığı yeni siparişi kaybetmesin.
    var draft = store(function (ls) { return JSON.parse(ls.getItem(draftKey(cBranch)) || "null"); });
    if (!cKey || !draft || draft.key === cKey) store(function (ls) { ls.removeItem(draftKey(cBranch)); });
    if (cKey) store(function (ls) { ls.setItem(sentKey(cBranch), cKey); });
  }
})();
