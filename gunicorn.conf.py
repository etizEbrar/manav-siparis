"""gunicorn ayarları (gunicorn bu dosyayı proje klasöründe kendiliğinden okur).

Uyanık tutma: Render'ın ücretsiz planı 15 dakika istek gelmeyince siteyi uyutuyor; uyanması
yaklaşık 1 dakika sürüyor. Sunucu açıkken 10 dakikada bir kendi /saglik/ adresini internet
üzerinden (Render'ın önünden geçerek) yoklar; bu bir gelen istek sayılır ve site uyumaz.
Yalnızca Render'da (RENDER_EXTERNAL_HOSTNAME varken) çalışır. Kapatmak için UYANIK_TUT=0.
GitHub'daki "Siteyi uyanık tut" görevi yedektir: site bir şekilde uyursa onu uyandırır.
"""

import os
import threading
import time
import urllib.request

ARALIK_DAKIKA = int(os.environ.get("UYANIK_TUT_DAKIKA", "10"))


def yokla(url, timeout=60):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status
    except Exception:
        return None


def _dongu(url, log):
    while True:
        time.sleep(ARALIK_DAKIKA * 60)
        if yokla(url) != 200:
            log.warning("Uyanık tutma: %s yanıt vermedi", url)


def when_ready(server):
    host = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
    if host and os.environ.get("UYANIK_TUT", "1") == "1":
        url = f"https://{host}/saglik/"
        threading.Thread(target=_dongu, args=(url, server.log), daemon=True, name="uyanik-tut").start()
        server.log.info("Uyanık tutma açık: %s her %d dakikada bir yoklanacak", url, ARALIK_DAKIKA)
