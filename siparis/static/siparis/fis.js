/* Hazırlama fişini yazdırma: yalnızca fiş basılır, kâğıdın en üstünden başlar.
   Kenar boşluğu 0 olunca tarayıcı üst/alt bilgiyi (tarih, adres, "1/1") basacak yer bulamaz.
   Sayfa yüksekliği bilerek verilmez: fiş yazıcısı sürücüleri özel boyu tanımayınca tarayıcı küçük
   sayfayı kendi kâğıdının ortasına yerleştiriyor, fişin üstünde ve altında metrelerce boşluk çıkıyordu.
   Fişin bittiği yerde kâğıdı kesmek yazıcı sürücüsünün işidir (rulo kâğıt boyu + "belge sonunda kes"). */
(function () {
  "use strict";
  function before() {
    if (!document.getElementById("hazirlama-fisi")) return;
    var st = document.getElementById("fis-sayfa") || document.createElement("style");
    st.id = "fis-sayfa";
    st.textContent = "@page { margin: 0; }";
    document.head.appendChild(st);
  }
  function after() {
    var st = document.getElementById("fis-sayfa");
    if (st) st.remove();
  }
  window.addEventListener("beforeprint", before);
  window.addEventListener("afterprint", after);
})();
