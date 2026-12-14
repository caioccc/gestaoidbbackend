from django.apps import AppConfig


class CfoConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'cfo'
    verbose_name = 'CFO - Curso de Formação de Obreiros'

    def ready(self):
        from . import signals  # noqa: F401
