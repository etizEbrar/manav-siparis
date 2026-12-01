import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Manav yöneticisi (yönetim paneli) hesabı oluşturur."

    def add_arguments(self, parser):
        parser.add_argument("--kullanici", help="Kullanıcı adı")
        parser.add_argument("--sifre-ortamdan", metavar="DEGISKEN", help="Şifreyi bu ortam değişkeninden oku (otomasyon için)")

    def handle(self, *args, **opts):
        import os

        User = get_user_model()
        username = opts["kullanici"] or input("Kullanıcı adı: ").strip()
        if not username:
            raise CommandError("Kullanıcı adı boş olamaz.")
        if User.objects.filter(username=username).exists():
            raise CommandError(f"“{username}” kullanıcı adı zaten kullanılıyor.")
        if opts["sifre_ortamdan"]:
            password = os.environ.get(opts["sifre_ortamdan"], "")
        else:
            password = getpass.getpass("Şifre: ")
            if password != getpass.getpass("Şifre (tekrar): "):
                raise CommandError("Şifreler eşleşmiyor.")
        user = User(username=username, is_staff=True, is_superuser=True)
        try:
            validate_password(password, user)
        except ValidationError as e:
            raise CommandError(" ".join(e.messages))
        user.set_password(password)
        user.save()
        self.stdout.write(self.style.SUCCESS(f"Yönetici “{username}” oluşturuldu. /giris/ adresinden giriş yapabilirsiniz."))
