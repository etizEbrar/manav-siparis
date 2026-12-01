/* Siparişler ekranı: sayfayı yenilemeden yeni siparişleri sıraya ekle (basit yoklama) ve ses çal. */
(function () {
  "use strict";
  var list = document.getElementById("siparis-satirlari");
  if (!list) return;
  function pollUrl() {
    var q = new URLSearchParams(window.location.search);
    if (list.dataset.secili) q.set("siparis", list.dataset.secili); else q.set("bos", "1");
    return list.dataset.url + "?" + q.toString();
  }
  var seen = {};
  list.querySelectorAll("li[data-id]").forEach(function (li) { seen[li.dataset.id] = true; });
  var baseTitle = document.title;
  var conn = document.getElementById("baglanti");
  var last = document.getElementById("son-kontrol");
  var waiting = document.getElementById("bekleyen-sayi");

  // Yeni sipariş gelince kısa, yumuşak bir ses (tarayıcı izin verirse: sayfaya bir kez tıklanınca açılır).
  var audioCtx = null;
  function unlockAudio() {
    try { audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)(); if (audioCtx.state === "suspended") audioCtx.resume(); } catch (e) {}
  }
  document.addEventListener("click", unlockAudio, { once: true });
  document.addEventListener("keydown", unlockAudio, { once: true });
  function chime() {
    if (!audioCtx) return;
    try {
      [0, 0.22].forEach(function (t, i) {
        var o = audioCtx.createOscillator(), g = audioCtx.createGain();
        o.frequency.value = i ? 880 : 660; o.type = "sine";
        g.gain.setValueAtTime(0.0001, audioCtx.currentTime + t);
        g.gain.exponentialRampToValueAtTime(0.25, audioCtx.currentTime + t + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + t + 0.2);
        o.connect(g); g.connect(audioCtx.destination); o.start(audioCtx.currentTime + t); o.stop(audioCtx.currentTime + t + 0.22);
      });
    } catch (e) {}
  }
  function pad(n) { return (n < 10 ? "0" : "") + n; }

  function poll() {
    fetch(pollUrl(), { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
      .then(function (r) {
        if (r.redirected || r.status === 403) { var e = new Error("oturum"); e.session = true; throw e; }
        if (!r.ok) throw new Error();
        return r.text();
      })
      .then(function (html) {
        var scroll = list.scrollTop;
        list.innerHTML = html;
        list.scrollTop = scroll;
        var fresh = 0;
        list.querySelectorAll("li[data-id]").forEach(function (li) {
          if (!seen[li.dataset.id]) { li.classList.add("is-fresh"); seen[li.dataset.id] = true; fresh++; }
        });
        if (fresh) chime();
        var any = list.querySelector("li[data-yeni-toplam]");
        var n = any ? parseInt(any.dataset.yeniToplam, 10) : 0;
        if (any && waiting) waiting.textContent = any.dataset.bekleyen;
        document.title = (n ? "(" + n + ") " : "") + baseTitle;
        try { last.textContent = new Date().toLocaleTimeString("tr-TR", { timeZone: "Europe/Istanbul" }); }
        catch (e) { var d = new Date(); last.textContent = pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds()); }
        conn.hidden = true;
      })
      .catch(function (e) {
        conn.textContent = e && e.session ? "· oturum kapandı, lütfen sayfayı yenileyip giriş yapın" : "· bağlantı yok, yeniden deneniyor";
        conn.hidden = false;
      });
  }
  setInterval(poll, 10000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
})();
