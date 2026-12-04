/* Siparişler ekranı: sayfayı yenilemeden yeni siparişleri sıraya ekle (basit yoklama) ve ses çal. */
(function () {
  "use strict";
  var list = document.getElementById("siparis-satirlari");
  if (!list) return;
  // Telefonda/tablette liste fişin üstünde kalır: bir siparişe dokununca doğrudan fişe kaydır.
  if (window.matchMedia && window.matchMedia("(max-width: 860px)").matches && /\/yonetim\/siparis\/\d+\//.test(location.pathname)) {
    var secili = document.querySelector(".secili");
    if (secili && secili.scrollIntoView) secili.scrollIntoView({ block: "start" });
  }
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
  var newEl = document.getElementById("yeni-sayi");
  var emptyTitle = document.getElementById("secili-bos-baslik");
  var lastNew = newEl ? parseInt(newEl.textContent, 10) || 0 : 0;
  function setTitle(n) { document.title = (n ? "(" + n + ") " : "") + baseTitle; }
  setTitle(lastNew);  // açılışta da "(3) Siparişler" görünsün, ilk yoklamayı beklemesin

  // Yeni sipariş sesi. Tarayıcı sesi ancak kullanıcı sayfaya bir kez tıkladıktan sonra açar.
  // Ses bağlamı sayfa açılırken kurulur: siparişe ya da "Teslim edildi"ye tıklanarak gelinen sayfada
  // Chrome/Edge sesi hemen açar (önceden yeni sayfada tekrar tıklanana kadar ses çıkmıyordu).
  // Hâlâ kapalıysa "Sipariş sesi kapalı" düğmesi görünür.
  var AC = window.AudioContext || window.webkitAudioContext;
  var audioCtx = null;
  var sesBtn = document.getElementById("ses-ac");
  function running() { return !!audioCtx && audioCtx.state === "running"; }
  function showSoundButton() { if (sesBtn) sesBtn.hidden = !AC || running(); }
  function unlockAudio() {
    if (!AC || running()) return;
    try {
      audioCtx = audioCtx || new AC();
      audioCtx.onstatechange = showSoundButton;
      if (audioCtx.state === "suspended") audioCtx.resume().then(showSoundButton, function () {});
    } catch (e) {}
    showSoundButton();
  }
  unlockAudio();
  document.addEventListener("click", unlockAudio);
  document.addEventListener("keydown", unlockAudio);
  function chime() {
    if (!running()) return;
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
  if (sesBtn) sesBtn.addEventListener("click", function () { unlockAudio(); setTimeout(chime, 80); });  // deneme sesi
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
        var any = list.querySelector("li[data-yeni-toplam]");
        var n = any ? parseInt(any.dataset.yeniToplam, 10) : 0;
        // Süzgeç açıkken ya da "Teslim edilenler"deyken yeni sipariş listede görünmez; yeni sayısı
        // arttıysa yine de ses çalsın.
        if (fresh || n > lastNew) chime();
        lastNew = n;
        if (any && waiting) waiting.textContent = any.dataset.bekleyen;
        setTitle(n);
        if (emptyTitle && list.querySelector("li[data-id]")) emptyTitle.textContent = "Soldan bir sipariş seçin.";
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
