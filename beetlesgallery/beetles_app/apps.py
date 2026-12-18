from django.apps import AppConfig

class BeetlesAppConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'beetlesgallery.beetles_app'

    def ready(self):
        # Import models to ensure signals register when the app boots
        import beetlesgallery.beetles_app.models  # noqa: F401
        import beetlesgallery.beetles_app.game_crops  # noqa: F401 (cuts a new batch's crops on the worker)
        import beetlesgallery.beetles_app.game_negatives  # noqa: F401 (each new answer writes its negative labels)
        from beetlesgallery.beetles_app import auth_sessions, knowledge_key_builder, scoped_access, taxonomy_cache

        auth_sessions.register_signals()
        taxonomy_cache.register_signals()
        knowledge_key_builder.register_signals()
        scoped_access.register_signals()