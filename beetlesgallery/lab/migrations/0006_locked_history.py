from django.db import migrations

# What was written down about samples stays as it is: the database itself refuses to change or delete it, whoever asks (docs/samples.md, "Locked
# history"). For each table: the columns that may still change, those that may only become empty, and the rows that it goes for.
# A column that is added later is locked by itself.
LOCKED = {
    "lab_update": (["table", "number"], ["by_id", "once"], "true"),   # what it is about can get another number, or go (merging.py, undoing.py)
    "lab_download": ([], ["by_id"], "true"),
    "lab_historicalname": ([], ["history_user_id"], "true"),
    "lab_load": (["state", "state_since", "report"], ["by_id"], "old.state not in ('checking', 'checked', 'loading')"),   # when it is saved, it can be undone
}
SHUT = "(current_setting('lab.unlocked', true) = 'yes') is not true"   # locking.unlocked opens it for one transaction
REFUSE = """
    create function lab_refuse() returns trigger language plpgsql as $$ begin
        raise exception 'What was written down about samples stays as it is (% of %)', tg_op, tg_table_name using errcode = 'restrict_violation';
    end $$
"""


def lock(table, may_change, may_go, rows):
    others = f"array{[*may_change, *may_go]}::text[]"
    different = [f"to_jsonb(old) - {others} is distinct from to_jsonb(new) - {others}",
                 *(f"new.{column} is distinct from old.{column} and new.{column} is not null" for column in may_go)]
    return [
        f"create trigger {table}_stays_the_same before update on {table} for each row when ({SHUT} and {rows} and ({' or '.join(different)})) execute function lab_refuse()",
        f"create trigger {table}_stays before delete on {table} for each row when ({SHUT}) execute function lab_refuse()",
        f"create trigger {table}_is_not_emptied before truncate on {table} for each statement when ({SHUT}) execute function lab_refuse()"]


class Migration(migrations.Migration):

    dependencies = [
        ("lab", "0005_downloads_and_names_that_stay"),
    ]

    operations = [
        migrations.RunSQL([REFUSE, *(line for table, about in LOCKED.items() for line in lock(table, *about))], ["drop function lab_refuse() cascade"]),
    ]
