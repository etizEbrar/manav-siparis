import os

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = (
        "Sunucu her açıldığında çalışır: ADMIN_USERNAME / ADMIN_PASSWORD ortam değişkenlerindeki "
        "yönetici yoksa oluşturur. Varsa dokunmaz (şifresi panelden değiştirilmiş olabilir)."
    )

    def handle(self, *args, **options):
        username = os.environ.get("ADMIN_USERNAME", "manav").strip()
        password = os.environ.get("ADMIN_PASSWORD", "")
        User = get_user_model()
        if User.objects.filter(username=username).exists():
            self.stdout.write(f"Yönetici “{username}” zaten var.")
            return
        if not password:
            self.stdout.write(self.style.WARNING("ADMIN_PASSWORD verilmedi; yönetici oluşturulmadı."))
            return
        user = User(username=username, is_staff=True, is_superuser=True)
        try:
            validate_password(password, user)
        except ValidationError as e:
            # Site yine açılsın; sorun kayıtlarda görünsün.
            self.stdout.write(self.style.ERROR("Yönetici oluşturulmadı, şifre uygun değil: " + " ".join(e.messages)))
            return
        user.set_password(password)
        user.save()
        self.stdout.write(self.style.SUCCESS(f"Yönetici “{username}” oluşturuldu."))
