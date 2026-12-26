from django.db import migrations, models

import apps.core.fields

COPIED = ("host", "port", "security", "username", "password")


def copy_server(apps, schema_editor):
    """Keep a mailbox that was already chosen."""
    for row in apps.get_model("sending", "SystemEmail").objects.select_related("server"):
        if row.server.kind != "smtp":
            row.delete()
            continue
        for name in COPIED:
            setattr(row, name, getattr(row.server, name))
        row.save()


class Migration(migrations.Migration):
    # PostgreSQL cannot change a table in the transaction that has just changed its rows.
    atomic = False

    dependencies = [("sending", "0005_system_email")]

    operations = [
        migrations.AddField("systememail", "host", models.CharField("Mail server", default="", max_length=200), preserve_default=False),
        migrations.AddField("systememail", "port", models.PositiveIntegerField(default=465)),
        migrations.AddField(
            "systememail",
            "security",
            models.CharField(
                choices=[
                    ("starttls", "STARTTLS (port 587)"),
                    ("tls", "TLS (port 465)"),
                    ("none", "None (only for a server on this computer)"),
                ],
                default="tls",
                max_length=10,
            ),
        ),
        migrations.AddField("systememail", "username", models.CharField(blank=True, max_length=200)),
        migrations.AddField("systememail", "password", apps.core.fields.EncryptedTextField(blank=True)),
        migrations.AddField("systememail", "invitations", models.BooleanField("Also send team invitations", default=False)),
        migrations.AddField("systememail", "sign_ups", models.BooleanField("Also send free trial sign-up links", default=False)),
        migrations.AlterField("systememail", "from_email", models.EmailField("From address", max_length=254)),
        migrations.RunPython(copy_server, migrations.RunPython.noop),
        migrations.RemoveField("systememail", "server"),
    ]
