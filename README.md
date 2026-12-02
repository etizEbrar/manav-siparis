# Manav Sipariş

Restoran şubelerinin telefondan sebze-meyve siparişi verdiği, manavın siparişleri ayrı bir
bilgisayarda görüp hazırlama fişi yazdırdığı ve Excel'e indirdiği uygulama.

- Django 5.2 (yerleşik oturum açma), sunucuda oluşturulan sayfalar, openpyxl ile gerçek `.xlsx`.
- Yerelde SQLite, üretimde PostgreSQL (`DATABASE_URL`). Tüm tarih ve saatler Europe/Istanbul.

## 1. Kurulum ve çalıştırma

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
python manage.py migrate
```

```bash
python manage.py runserver 0.0.0.0:8001
```

Aynı ağdaki telefondan `http://<bilgisayarın-ip-adresi>:8001/` adresiyle denenebilir.
Testler için:

```bash
python manage.py test siparis
```

## 2. İlk yönetici (manav) hesabı

```bash
python manage.py yonetici_olustur
```

Kullanıcı adı ve şifre sorulur. Ardından `http://localhost:8001/giris/` adresinden giriş yapın;
yönetim paneli (`/yonetim/`) açılır.

## 3. Örnek ürün listesi

```bash
python manage.py ornek_subeleri_kur
```

50 meyve-sebzelik örnek **ortak ürün listesi** (hepsi kg) kurar. Müşteri ya da sipariş oluşturmaz;
müşteri listesi boş başlar.

**Ürün listesi** sayfasında:
- **Ürün ekle:** adı yazıp "Listeye ekle". Alt alta birden çok ürün yazılabilir (`Maydanoz ; bağ` gibi birim de yazılabilir).
  Ürün tüm müşterilere hemen eklenir.
- **Düzenle / çıkar / sırala:** tabloda adı, birimi ya da sıra numarasını değiştirip kaydedin. "Çıkar" sütunundaki
  **Tümü** kutusu bütün ürünleri işaretler (örnek listeyi gerçek listeyle değiştirmek için).

Eski siparişler ve fişler bu değişikliklerden etkilenmez.

## 4. Müşteriler

- **Manav ekler:** Müşteriler → restoran adı, (isteğe bağlı) telefon, kullanıcı adı, şifre → **Müşteriyi ekle**.
  Restoran hemen sipariş verebilir; kullanıcı adı ve şifreyi restorana iletin.
- **Restoran kendisi kayıt olur:** giriş sayfasındaki **Kayıt olun** → restoran adı, telefon, kullanıcı adı, şifre.
  Hesap kapalı açılır; Siparişler sayfasında "yeni restoran kaydı onay bekliyor" uyarısı çıkar, Müşteriler sayfasında
  **Onayla** ya da **Reddet** denir. Aynı adresten saatte en fazla 10 kayıt yapılabilir (Render'da gerçek adres Cloudflare'in
  `CF-Connecting-IP` başlığından okunur).

Kullanıcı adındaki Türkçe harfler ve büyük harfler sadeleşir ("Karaköy" → `karakoy`).

## 5. Siparişler ekranı

- Solda bekleyen siparişler **geliş sırasıyla** (ilk gelen en üstte) numaralı listelenir: `1 Karaköy`, `2 Fişekhane`…
  Yeni sipariş gelince liste 10 saniye içinde kendiliğinden yenilenir ve kısa bir ses çalar.
- Bir siparişe tıklayınca sağda fişi açılır. Fiş Excel dosyasıyla aynı düzendedir; **Hazırlama fişini yazdır**
  ekranda görüneni 80 mm fiş yazıcısına basar (kâğıt fiş boyu kadar kullanılır). **Excel’e indir** aynı fişi .xlsx olarak verir.
- **Teslim edildi** denince sipariş listeden çıkar ve sıradaki açılır; "Teslim edilenler" sekmesinde durur.
- Müşteri, teslim tarihi ve duruma göre süzmek için listenin altındaki **Süz**'ü kullanın.

## 6. Deneme siparişi

1. Telefondan (veya gizli pencereden) müşteri kullanıcı adı/şifresiyle giriş yapın.
2. "Yarın"ı seçin, ürünlerin yanına kg yazın (`1,5`, `0,500` gibi; telefonda sayı klavyesi açılır),
   **Kontrol et** → **Siparişi gönder**.
3. Manav bilgisayarında **Siparişler** ekranında sipariş solda belirir; tıklayıp **Hazırlama fişini yazdır**.

## Yayına alma (Render.com)

Depoda hazır bir `render.yaml` var. Render bunu okuyup siteyi ve PostgreSQL veritabanını kendisi kurar.

1. render.com → GitHub ile giriş yapın.
2. **New → Blueprint** → bu depoyu (`manav-siparis`) seçin.
3. `ADMIN_PASSWORD` sorulunca manavın yönetici şifresini yazın (en az 8 karakter, harf ve rakam).
   Yönetici kullanıcı adı: `manav`.
4. **Apply / Deploy**. Birkaç dakika sonra site `https://manav-siparis.onrender.com` gibi bir adreste açılır.

İlk açılışta veritabanı tabloları, 50 ürünlük örnek liste ve yönetici hesabı kendiliğinden kurulur.
Sonraki açılışlarda bunlara dokunulmaz (manavın çıkardığı ürünler geri gelmez, değiştirdiği şifre ezilmez).
Gizli anahtar (`DJANGO_SECRET_KEY`) Render tarafından üretilir; depoda hiçbir şifre yoktur.

**Ücretsiz plan:** Site 15 dakika kullanılmazsa uyur (ilk açılış ~1 dk sürer); ücretsiz veritabanı 30 gün sonra silinir.
Kalıcı kullanım için `render.yaml` içindeki `plan: free` satırlarını `plan: starter` (site) ve `plan: basic-256mb`
(veritabanı) yapın ya da Render panelinden planı yükseltin.

Başka bir sunucuda: `.env.example` dosyasındaki değişkenleri ayarlayın (`DATABASE_URL`, `DJANGO_SECRET_KEY`,
`DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`), sonra
`python manage.py migrate && python manage.py createcachetable && python manage.py collectstatic --noinput` ve
`gunicorn manav.wsgi:application` ile HTTPS arkasında çalıştırın. (`createcachetable`, giriş kilidi ve kayıt
sınırı sayaçlarının tüm gunicorn işçileri arasında ortak tutulduğu tabloyu kurar; yoksa giriş ve kayıt hata verir.)
Sunucuda tarayıcıya bir yıllık HSTS bildirilir (yalnızca HTTPS); kapatmak için `DJANGO_HSTS_SECONDS=0`.

## Kurallar özeti

- Şube kimliği her zaman oturumdan alınır; formda şube alanı yoktur. Şubeler yalnızca kendi
  kataloglarını ve siparişlerini görür (başka şubenin sipariş adresi 404 döner).
- Her sipariş formunun tekil bir gönderim anahtarı vardır: çift dokunma ya da bağlantı koptuktan sonra
  tekrar gönderme ikinci sipariş oluşturmaz, ilk siparişin onayını gösterir.
- Siparişler şube adı, ürün adı, birim, miktar ve notun o anki kopyasını saklar; katalog değişse de eski
  fişler ve Excel dosyaları değişmez.
- Satın alma listesi g ve kg'ı kesin ondalık aritmetiğiyle kg olarak toplar; adet, bağ, kasa gibi
  birimler ayrı satırda kalır.
