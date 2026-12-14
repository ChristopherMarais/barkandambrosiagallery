"""
Access switches (areas.py): a switch can be taken away from one person as well as given, a superuser can change a
switch's default for the whole site, and every change is logged.

Every grant there is today stays what it is: "given" (allowed is true for all existing rows). No default is stored,
so every switch keeps the default written in the code, and nobody's access changes.
"""
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('beetles_app', '0063_knowledge_uploads'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='areagrant',
            name='allowed',
            field=models.BooleanField(default=True, help_text='Yes: given to this person. No: taken away from them.'),
        ),
        migrations.CreateModel(
            name='AccessDefault',
            fields=[
                ('key', models.CharField(help_text='The switch (areas.py)', max_length=30, primary_key=True, serialize=False)),
                ('level', models.CharField(max_length=10)),
                ('changed_at', models.DateTimeField(auto_now=True)),
                ('changed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'access_default',
            },
        ),
        migrations.CreateModel(
            name='AccessChange',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('by_name', models.CharField(blank=True, max_length=150)),
                ('person_name', models.CharField(blank=True, max_length=150)),
                ('whole_site', models.BooleanField(default=False, help_text="A default for everybody, not one person's switch")),
                ('switch', models.CharField(max_length=30)),
                ('before', models.CharField(max_length=10)),
                ('after', models.CharField(max_length=10)),
                ('via', models.CharField(help_text='Where it was changed: account, request, access or admin', max_length=10)),
                ('by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('person', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'access_change',
                'ordering': ['-created_at', '-id'],
            },
        ),
    ]
