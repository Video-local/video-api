from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('matches', '0031_video_fix_review'),
    ]

    operations = [
        migrations.AddField(
            model_name='video',
            name='analyzed_at',
            field=models.CharField(blank=True, max_length=40),
        ),
    ]
