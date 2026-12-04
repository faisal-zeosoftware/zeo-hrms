# v1.103.0 – a design for one customer / supplier (the Sales, Purchase and Accounting documents)

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('PrintTemplates', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='printdefault',
            name='partner_id',
            field=models.IntegerField(blank=True, db_index=True, help_text='empty = every customer / supplier', null=True),
        ),
        migrations.AlterUniqueTogether(
            name='printdefault',
            unique_together={('doc_type', 'branch_id', 'language', 'partner_id')},
        ),
    ]
