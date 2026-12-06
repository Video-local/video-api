from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('matches', '0030_video_original_lines'),
    ]

    operations = [
        migrations.AddField(
            model_name='video',
            name='fix_review',
            field=models.CharField(blank=True, max_length=64),
        ),
    ]
