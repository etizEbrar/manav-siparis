"""Giriş kilidi ve kayıt sınırı sayaçlarının veritabanı önbellek tablosu.

Sunucuda (DATABASE_URL varken) önbellek veritabanında tutulur. Tablo eskiden yalnızca başlatma
komutundaki "createcachetable" adımıyla oluşuyordu; o adım unutulursa giriş ve kayıt 500 hatası
veriyordu. Artık her "migrate" tabloyu da kurar. Önbellek veritabanında değilse hiçbir şey yapmaz.
"""

from django.core.management import call_command
from django.db import migrations


def create_cache_table(apps, schema_editor):
    call_command("createcachetable", database=schema_editor.connection.alias, verbosity=0)


class Migration(migrations.Migration):
    dependencies = [("siparis", "0003_kayit_onayi")]
    operations = [migrations.RunPython(create_cache_table, migrations.RunPython.noop)]
