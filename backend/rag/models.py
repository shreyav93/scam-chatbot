from django.db import models

class Source(models.Model):
    title = models.CharField(max_length=300)
    publisher = models.CharField(max_length=100)
    url = models.URLField(unique=True)
    category = models.CharField(max_length=50, blank=True)   # e.g. "impersonation"
    channel = models.CharField(max_length=30, blank=True)    # phone / email / text / any
    last_reviewed = models.DateField(null=True, blank=True)
    active = models.BooleanField(default=True)
    content_hash = models.CharField(max_length=64, blank=True)
    last_ingested = models.DateTimeField(null=True, blank=True)

class Chunk(models.Model):
    source = models.ForeignKey(Source, on_delete=models.CASCADE, related_name="chunks")
    position = models.PositiveIntegerField()
    text = models.TextField()
    embedding = models.JSONField()

class UsageCounter(models.Model):
    key = models.CharField(max_length=100, unique=True)
    count = models.PositiveIntegerField(default=0)

class QueryLog(models.Model):
    FAILURE_STATUS = 400   # any 4xx/5xx response means the user did not get an answer

    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    response_time_ms = models.FloatField()
    status_code = models.PositiveSmallIntegerField()
    error_type = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-timestamp"]

    def __str__(self):
        return f"{self.timestamp} - HTTP {self.status_code}"

    @property
    def is_failure(self):
        return self.status_code >= self.FAILURE_STATUS