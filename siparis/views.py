import hashlib
import time
import unicodedata

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.db import IntegrityError
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from .access import client_ip
from .musteri import check_customer, create_customer, normalize_username

LOGIN_FAIL_LIMIT = 5
LOGIN_LOCK_SECONDS = 15 * 60


class GirisForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Kullanıcı adı ya da şifre yanlış. Şifredeki büyük-küçük harflere dikkat edin.",
    }


def canonical_username(raw):
    """Girişte yazılanı kayıttaki kullanıcı adına çevirir.

    Kayıtta "Karaköy" yazan restoranın kullanıcı adı "karakoy" olur; girişte yine "Karaköy"
    yazdığında da girebilsin. Yazılan ad aynen kayıtlıysa (ör. yönetici) dokunulmaz.
    """
    raw = (raw or "").strip()
    if not raw or "\x00" in raw or len(raw) > 150:
        # Form bunları zaten reddeder; NUL'lu ad PostgreSQL sorgusunda 500 hatası verirdi.
        return raw
    User = get_user_model()
    if not User.objects.filter(username=raw).exists():
        norm = normalize_username(raw)
        if norm != raw and User.objects.filter(username=norm).exists():
            return norm
    return raw


@login_required
def yonlendir(request):
    if request.user.is_staff:
        return redirect("yonetim_panel")
    return redirect("siparis_yeni")


def _attempts(key):
    """Penceredeki deneme sayısı (bkz. _count_attempt)."""
    v = cache.get(key)
    return v[0] if isinstance(v, tuple) and v[1] > time.time() else 0


def _count_attempt(key, seconds):
    """Deneme sayacını bir artırır. Pencere ilk denemeyle başlar; sonraki denemeler uzatmaz.

    Sayı, pencerenin bitiş anıyla birlikte saklanır: veritabanı önbelleğinde cache.incr()
    anahtarın süresini varsayılan 5 dakikaya çektiği için 15 dakikalık kilit 5 dakikaya inerdi.
    """
    now = time.time()
    count, until = 0, now + seconds
    v = cache.get(key)
    if isinstance(v, tuple) and v[1] > now:
        count, until = v
    cache.set(key, (count + 1, until), int(until - now) + 1)


def _fail_key(request, username):
    """Kilit anahtarı: IP + giriş formunun sadeleştirdiği kullanıcı adı.

    Giriş formu adı kırpar ve NFKC ile sadeleştirir ("ｆisekhane", "𝐟isekhane" → "fisekhane").
    Anahtar aynısını yapmazsa bu yazımların her biri ayrı sayaç alır ve kilit aşılır.
    Ad özetlenir: anahtar kısa kalır, NUL gibi karakterler veritabanı önbelleğine gitmez.
    """
    name = (username or "").strip()
    if len(name) <= 150:  # Django da daha uzun adı sadeleştirmez; böyle bir adla giriş olmaz.
        name = unicodedata.normalize("NFKC", name)
    digest = hashlib.sha256(name.lower().encode("utf-8", "replace")).hexdigest()[:32]
    # Hesabın şu anki şifresinin parmak izi: manav restorana yeni şifre verince anahtar değişir ve
    # kilit hemen kalkar (restoran 15 dakika beklemek zorunda kalmaz). Şifrenin kendisi değil,
    # veritabanındaki özetin özeti kullanılır.
    stamp = ""
    if name and "\x00" not in name and len(name) <= 150:
        pw = get_user_model().objects.filter(username=name).values_list("password", flat=True).first()
        if pw:
            stamp = hashlib.sha256(pw.encode()).hexdigest()[:10]
    return f"giris-hata:{client_ip(request)}:{digest}:{stamp}"


class GirisView(LoginView):
    """Django'nun giriş ekranı + kaba kuvvet denemelerine karşı basit kilit.

    Aynı kullanıcı adı ve IP için 5 hatalı denemeden sonra 15 dakika giriş denenemez.
    """

    redirect_authenticated_user = True
    form_class = GirisForm

    def post(self, request, *args, **kwargs):
        data = request.POST.copy()
        data["username"] = canonical_username(data.get("username"))
        request.POST = data
        key = _fail_key(request, request.POST.get("username"))
        if _attempts(key) >= LOGIN_FAIL_LIMIT:
            # Bağlanmamış form: kilitliyken şifre hiç denenmez (doğru olup olmadığı da sızmaz).
            form = self.get_form_class()(request=request, initial={"username": request.POST.get("username", "")})
            ctx = self.get_context_data(form=form, locked=True)
            return self.render_to_response(ctx, status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        # Formun doğruladığı değerler: ham POST değeri NUL içerebilir (PostgreSQL sorgusu hata
        # verir) ve kimlik doğrulamada kullanılan (NFKC ile sadeleşmiş) addan farklı olabilir.
        username = form.cleaned_data.get("username") or ""
        password = form.cleaned_data.get("password") or ""
        # Şifre doğru ama hesap kapalıysa nedenini söyle (onay bekliyor / kapatıldı).
        # Yalnızca doğru şifreyi bilen kişi bu mesajı görür; hatalı deneme sayılmaz.
        user = get_user_model().objects.filter(username=username).select_related("branch").first() if username else None
        if user is not None and not user.is_active and password and user.check_password(password):
            branch = getattr(user, "branch", None)
            form.errors.pop("__all__", None)
            if branch is not None and branch.awaiting_approval:
                # Hata değil, bekleme durumu: kırmızı uyarı yerine bilgi kutusunda gösterilir.
                notice = "Kaydınız alındı, manav onayı bekleniyor. Onaylandığında bu bilgilerle giriş yapabilirsiniz."
                return self.render_to_response(self.get_context_data(form=form, notice=notice))
            form.add_error(None, "Bu hesap kapatılmış. Lütfen manavınızla görüşün.")
            return self.render_to_response(self.get_context_data(form=form))
        _count_attempt(_fail_key(self.request, self.request.POST.get("username")), LOGIN_LOCK_SECONDS)
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(_fail_key(self.request, self.request.POST.get("username")))
        return super().form_valid(form)


# --- Restoranın kendi kaydı (manav onayıyla açılır) -------------------------------

# Aynı adresten saatte en fazla bu kadar kayıt. Türkiye'de mobil hatlar çok sayıda telefonu tek bir
# adresten çıkardığı için (CGNAT) aynı gün kayıt olan restoranlar aynı adresi paylaşabilir; robot
# tuzağı ve manav onayı ayrıca korur.
REGISTER_LIMIT_PER_HOUR = 10


@require_http_methods(["GET", "POST"])
def kayit(request):
    """Herkese açık kayıt formu. Hesap kapalı açılır; manav onaylayınca giriş yapılabilir."""
    if request.user.is_authenticated:
        return redirect("yonlendir")
    form = {"name": "", "phone": "", "username": ""}
    errors = {}
    if request.method == "POST":
        form = {k: (request.POST.get(k) or "").strip()[:150] for k in form}
        # Robot tuzağı: insanlar bu gizli alanı görmez ve doldurmaz.
        if request.POST.get("web_sitesi"):
            return render(request, "registration/kayit_tamam.html", {"username": normalize_username(form["username"])})
        ip_key = f"kayit:{client_ip(request)}"
        data, errors = check_customer(form["name"], form["phone"], form["username"], request.POST.get("password", ""))
        if "name" in errors and errors["name"].startswith("Bu adla"):
            errors["name"] += " Daha önce kayıt olduysanız giriş yapın ya da manavı arayın."
        if _attempts(ip_key) >= REGISTER_LIMIT_PER_HOUR:
            errors["genel"] = "Çok fazla kayıt denemesi yapıldı. Lütfen bir saat sonra tekrar deneyin ya da manavınızı arayın."
        if not errors:
            try:
                create_customer(data, approved=False)
            except IntegrityError:
                errors["genel"] = "Bu ad ya da kullanıcı adı az önce alındı. Lütfen başka bir tane deneyin."
            else:
                _count_attempt(ip_key, 60 * 60)
                return render(request, "registration/kayit_tamam.html", {"username": data["username"], "name": data["name"]})
    return render(request, "registration/kayit.html", {"form": form, "errors": errors}, status=400 if errors else 200)


def favicon(request):
    """Tarayıcıların kendiliğinden istediği /favicon.ico: 404 yerine uygulama simgesi."""
    from django.templatetags.static import static
    return redirect(static("siparis/ikon-192.png"))


def saglik(request):
    """Uyanık tutma ve izleme için hafif adres: veritabanına dokunmaz, hemen "ok" der.

    Render'ın ücretsiz planı 15 dakika istek gelmezse siteyi uyutur (uyanması ~1 dk sürer).
    GitHub'daki zamanlanmış görev bu adresi 5 dakikada bir yoklayarak siteyi uyanık tutar.
    """
    from django.http import HttpResponse
    r = HttpResponse("ok", content_type="text/plain; charset=utf-8")
    r["Cache-Control"] = "no-store"
    return r
