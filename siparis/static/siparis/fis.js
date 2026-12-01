/* Hazırlama fişini yazdırma: yalnızca fiş basılır, kâğıt 80 mm genişlikte ve fiş boyu kadar.
   Fiş ekranda da kâğıttaki ölçülerle (74 mm yazılabilir alan) çizildiği için yüksekliği doğrudan
   ölçülebilir; böylece yazıcı ayarı ne olursa olsun altta boş kâğıt çıkmaz. */
(function () {
  "use strict";
  function before() {
    var fis = document.getElementById("hazirlama-fisi");
    if (!fis) return;
    var mm = fis.offsetHeight * 25.4 / 96;
    var st = document.getElementById("fis-sayfa") || document.createElement("style");
    st.id = "fis-sayfa";
    st.textContent = "@page { size: 80mm " + Math.ceil(mm + 6 + 4) + "mm; margin: 3mm; }";
    document.head.appendChild(st);
  }
  function after() {
    var st = document.getElementById("fis-sayfa");
    if (st) st.remove();
  }
  window.addEventListener("beforeprint", before);
  window.addEventListener("afterprint", after);
})();
