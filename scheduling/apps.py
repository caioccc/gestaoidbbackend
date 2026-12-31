from django.apps import AppConfig


class SchedulingConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'scheduling'
    verbose_name = 'Escalas de Serviços'

    def ready(self):
        """Conecta os sinais de preservação do histórico."""
        from scheduling import signals  # noqa: F401, PLC0415
