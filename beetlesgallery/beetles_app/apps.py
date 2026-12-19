from django.apps import AppConfig


def _on_user_changed(sender, **kwargs):
    from django.db import transaction

    from beetlesgallery.beetles_app.views import (
        clear_account_directory_cache,
        clear_assignable_users_cache,
    )

    clear_assignable_users_cache()
    clear_account_directory_cache()
    transaction.on_commit(
        lambda: (clear_assignable_users_cache(), clear_account_directory_cache())
    )


class BeetlesAppConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'beetlesgallery.beetles_app'

    def ready(self):
        # Import models to ensure signals register when the app boots
        import beetlesgallery.beetles_app.models  # noqa: F401
        import beetlesgallery.beetles_app.game_crops  # noqa: F401 (cuts a new batch's crops on the worker)
        import beetlesgallery.beetles_app.game_negatives  # noqa: F401 (each new answer writes its negative labels)
        from django.contrib.auth import get_user_model
        from django.db.models.signals import post_delete, post_save

        from beetlesgallery.beetles_app import auth_sessions, game_board, knowledge_key_builder, scoped_access, taxonomy_cache

        user_model = get_user_model()
        post_save.connect(_on_user_changed, sender=user_model, dispatch_uid="beetles_app_user_cache_save")
        post_delete.connect(_on_user_changed, sender=user_model, dispatch_uid="beetles_app_user_cache_delete")

        auth_sessions.register_signals()
        game_board.register_signals()
        taxonomy_cache.register_signals()
        knowledge_key_builder.register_signals()
        scoped_access.register_signals()