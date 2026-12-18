"""
Idempotent data migration backfilling ImageAsset.added_by from HistoricalImageAsset creation records
(history_type="+", history_user_id referencing an existing User) where added_by is NULL.
"""
from django.conf import settings
from django.db import migrations

CHUNK = 500


def backfill_image_added_by(apps, schema_editor):
    db_alias = schema_editor.connection.alias
    ImageAsset = apps.get_model("beetles_app", "ImageAsset")
    HistoricalImageAsset = apps.get_model("beetles_app", "HistoricalImageAsset")
    user_app_label, user_model_name = settings.AUTH_USER_MODEL.split(".")
    User = apps.get_model(user_app_label, user_model_name)

    missing_ids = list(
        ImageAsset.objects.using(db_alias)
        .filter(added_by_id__isnull=True)
        .values_list("id", flat=True)
    )
    if not missing_ids:
        return

    valid_user_ids = set(User.objects.using(db_alias).values_list("pk", flat=True))
    if not valid_user_ids:
        return

    for start in range(0, len(missing_ids), CHUNK):
        batch_ids = missing_ids[start : start + CHUNK]
        creator_by_asset = {}
        history_rows = (
            HistoricalImageAsset.objects.using(db_alias)
            .filter(id__in=batch_ids, history_type="+", history_user_id__isnull=False)
            .order_by("history_date", "history_id")
            .values_list("id", "history_user_id")
        )
        for asset_id, user_id in history_rows:
            if asset_id not in creator_by_asset and user_id in valid_user_ids:
                creator_by_asset[asset_id] = user_id

        if not creator_by_asset:
            continue

        by_user = {}
        for asset_id, user_id in creator_by_asset.items():
            by_user.setdefault(user_id, []).append(asset_id)

        for user_id, asset_ids in by_user.items():
            ImageAsset.objects.using(db_alias).filter(
                id__in=asset_ids,
                added_by_id__isnull=True,
            ).update(added_by_id=user_id)


class Migration(migrations.Migration):
    DATA_MIGRATION_REVIEWED = (
        "Reads HistoricalImageAsset creation rows (history_type='+') and backfills "
        "ImageAsset.added_by only where currently NULL; reverse is a no-op."
    )

    dependencies = [
        ("beetles_app", "0080_scoped_assignments_and_upload_ownership"),
    ]

    operations = [
        migrations.RunPython(backfill_image_added_by, migrations.RunPython.noop),
    ]
