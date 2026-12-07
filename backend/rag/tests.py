from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from . import confidence, metrics
from .guardrails import LimitReached
from .ingestion import UPLOAD_URL_PREFIX
from .models import Chunk, QueryLog, Source

TODAY = date(2026, 11, 10)

# Toy 3-d "embeddings": each axis is a topic
GIFT_CARDS, URGENCY, WEATHER = [1, 0, 0], [0, 1, 0], [0, 0, 1]
VECTORS = {"gift": GIFT_CARDS, "urgent": URGENCY, "weather": WEATHER}


def fake_embed(texts):
    return [next(v for k, v in VECTORS.items() if k in t.lower()) for t in texts]


def hit(source_id, url, vector, score=0.75, publisher="Pub", reviewed=TODAY, words=80):
    source = SimpleNamespace(url=url, publisher=publisher, last_reviewed=reviewed, last_ingested=None)
    chunk = SimpleNamespace(source_id=source_id, source=source, embedding=vector,
                            text=" ".join(["word"] * words))
    return chunk, score


ANSWER = """Warning signs I notice:
- Asking for gift cards is a scam sign [1].
- Urgent pressure to pay now is a red flag [2].
What to do next:
- Hang up and call a number you trust about the gift card request [1]."""


class ParsingTests(SimpleTestCase):
    def test_cited_numbers_handles_grouped_citations(self):
        self.assertEqual(confidence.cited_numbers("a [1] b [2, 3] c [4][5]"), {1, 2, 3, 4, 5})

    def test_split_agreement_strips_line(self):
        text, label = confidence.split_agreement("- point [1]\nSource check: Conflict")
        self.assertEqual(text, "- point [1]")
        self.assertEqual(label, "conflict")

    def test_extract_claims_uses_bullets(self):
        claims = confidence.extract_claims(ANSWER)
        self.assertEqual(len(claims), 3)
        self.assertEqual(claims[1], ("Urgent pressure to pay now is a red flag.", {2}))


class ReliabilityTests(SimpleTestCase):
    def test_government_outranks_unknown_site(self):
        gov, _ = hit(1, "https://www.consumerfinance.gov/a", GIFT_CARDS)
        blog, _ = hit(2, "https://scamtips.example.com/a", GIFT_CARDS)
        g, label, _ = confidence.source_reliability(gov.source, "q", gov.text, TODAY)
        b, _, _ = confidence.source_reliability(blog.source, "q", blog.text, TODAY)
        self.assertEqual(label, "Official government source")
        self.assertGreater(g, b)

    def test_stale_and_archived_pages_lose_reliability(self):
        fresh, _ = hit(1, "https://www.consumerfinance.gov/a", GIFT_CARDS)
        old, _ = hit(2, "https://www.consumerfinance.gov/archive/a", GIFT_CARDS, reviewed=date(2021, 1, 1))
        f, _, _ = confidence.source_reliability(fresh.source, "q", fresh.text, TODAY)
        o, _, notes = confidence.source_reliability(old.source, "q", old.text, TODAY)
        self.assertLess(o, f)
        self.assertTrue(any("archived" in n for n in notes))

    def test_primary_authority_bonus(self):
        ncoa, _ = hit(1, "https://www.ncoa.org/a", GIFT_CARDS)
        irs, _ = hit(2, "https://www.irs.gov/a", GIFT_CARDS)
        _, _, notes = confidence.source_reliability(irs.source, "Is this IRS tax call real?", irs.text, TODAY)
        self.assertIn("primary authority on this topic", notes)
        n, _, _ = confidence.source_reliability(ncoa.source, "Is this IRS tax call real?", ncoa.text, TODAY)
        self.assertLess(n, 1.0)


class AssessTests(SimpleTestCase):
    def assess(self, hits, answer=ANSWER, agreement="agree"):
        return confidence.assess("gift card call", answer, hits, fake_embed, agreement, TODAY)

    def test_no_hits_is_unrated(self):
        conf, details = self.assess([])
        self.assertEqual(conf["level"], "none")
        self.assertEqual(details, [])

    def test_well_supported_answer_scores_high(self):
        conf, details = self.assess([
            hit(1, "https://www.consumerfinance.gov/a", GIFT_CARDS, publisher="CFPB"),
            hit(2, "https://www.ncoa.org/b", URGENCY, publisher="NCOA"),
        ])
        self.assertEqual(conf["level"], "high")
        self.assertTrue(all(d["supports"] for d in details))
        self.assertEqual(conf["factors"]["quantity"]["count"], 2)
        self.assertEqual(conf["factors"]["quantity"]["detail"], "CFPB, NCOA.")

    def test_more_unrelated_sources_do_not_raise_score(self):
        base = [hit(1, "https://www.consumerfinance.gov/a", GIFT_CARDS),
                hit(2, "https://www.ncoa.org/b", URGENCY)]
        padded = base + [hit(3, "https://www.weather.gov/c", WEATHER),
                         hit(4, "https://www.noaa.gov/d", WEATHER)]
        self.assertEqual(self.assess(base)[0]["score"], self.assess(padded)[0]["score"])

    def test_same_publisher_counts_less_than_independent(self):
        same = [hit(1, "https://www.consumerfinance.gov/a", GIFT_CARDS),
                hit(2, "https://www.consumerfinance.gov/b", URGENCY)]
        independent = [hit(1, "https://www.consumerfinance.gov/a", GIFT_CARDS),
                       hit(2, "https://www.ftc.gov/b", URGENCY)]
        conf_same, conf_ind = self.assess(same)[0], self.assess(independent)[0]
        self.assertEqual(conf_same["factors"]["quantity"]["count"], 1)
        self.assertEqual(conf_ind["factors"]["quantity"]["count"], 2)
        self.assertLess(conf_same["score"], conf_ind["score"])

    def test_conflict_is_capped(self):
        hits = [hit(1, "https://www.consumerfinance.gov/a", GIFT_CARDS),
                hit(2, "https://www.ncoa.org/b", URGENCY)]
        conf, _ = self.assess(hits, agreement="conflict")
        self.assertLessEqual(conf["score"], confidence.CONFLICT_CAP)
        self.assertNotEqual(conf["level"], "high")

    def test_citing_the_wrong_passage_scores_low(self):
        hits = [hit(1, "https://www.weather.gov/a", WEATHER),
                hit(2, "https://www.noaa.gov/b", WEATHER)]
        conf, details = self.assess(hits)
        self.assertEqual(conf["level"], "low")
        self.assertLessEqual(conf["score"], confidence.NO_GROUNDING_CAP)
        self.assertFalse(any(d["supports"] for d in details))

    def test_uncited_claims_reduce_relevance(self):
        hits = [hit(1, "https://www.consumerfinance.gov/a", GIFT_CARDS),
                hit(2, "https://www.ncoa.org/b", URGENCY)]
        uncited = ANSWER.replace(" [2]", "")
        full = self.assess(hits)[0]["factors"]["relevance"]["score"]
        partial_conf = self.assess(hits, answer=uncited)[0]
        self.assertLess(partial_conf["factors"]["relevance"]["score"], full)


def log(ms, status=200, error_type="", days_ago=0):
    entry = QueryLog.objects.create(response_time_ms=ms, status_code=status, error_type=error_type)
    if days_ago:
        QueryLog.objects.filter(pk=entry.pk).update(timestamp=timezone.now() - timedelta(days=days_ago))
    return entry


class MetricsTests(TestCase):
    def test_summary_with_no_traffic(self):
        stats = metrics.summarize(QueryLog.objects.all())
        self.assertEqual(stats["total"], 0)
        self.assertEqual(stats["failure_rate"], 0.0)
        self.assertIsNone(stats["avg_ms"])

    def test_summary_counts_4xx_and_5xx_as_failures(self):
        log(100)
        log(300)
        log(50, 400, "invalid_input")
        log(1000, 502, "RuntimeError")
        stats = metrics.summarize(QueryLog.objects.all())
        self.assertEqual(stats["total"], 4)
        self.assertEqual(stats["failed"], 2)
        self.assertEqual(stats["server_errors"], 1)
        self.assertEqual(stats["client_errors"], 1)
        self.assertEqual(stats["failure_rate"], 50.0)
        self.assertEqual(stats["avg_ms"], 362.5)
        self.assertEqual(stats["avg_success_ms"], 200.0)
        self.assertEqual(stats["max_ms"], 1000.0)

    def test_window_excludes_older_logs(self):
        log(100)
        log(100, days_ago=10)
        logs, start_date = metrics.window(7)
        self.assertEqual(logs.count(), 1)
        self.assertEqual(start_date, timezone.localdate() - timedelta(days=6))

    def test_daily_history_fills_quiet_days(self):
        log(100)
        log(300, 502, "RuntimeError")
        log(200, days_ago=2)
        logs, start_date = metrics.window(7)
        history = metrics.daily_history(logs, start_date)
        self.assertEqual(len(history), 7)
        today, yesterday, two_days_ago = history[:3]
        self.assertEqual(today["day"], timezone.localdate())
        self.assertEqual((today["total"], today["failed"], today["failure_rate"]), (2, 1, 50.0))
        self.assertEqual(today["avg_ms"], 200.0)
        self.assertEqual((yesterday["total"], yesterday["avg_ms"]), (0, None))
        self.assertEqual(two_days_ago["total"], 1)

    def test_failure_breakdown_groups_by_cause(self):
        log(10, 429, "rate_limited")
        log(10, 429, "rate_limited")
        log(10, 502, "RuntimeError")
        log(10)
        breakdown = metrics.failure_breakdown(QueryLog.objects.all())
        self.assertEqual(breakdown[0], {"status_code": 429, "error_type": "rate_limited", "count": 2})
        self.assertEqual(len(breakdown), 2)


class AskLoggingTests(TestCase):
    def post(self, body):
        return self.client.post("/api/ask/", body, content_type="application/json")

    @patch("rag.views.answer", return_value={"answer": "ok"})
    def test_success_is_logged_without_error(self, _):
        self.assertEqual(self.post({"question": "Is this a scam?"}).status_code, 200)
        entry = QueryLog.objects.get()
        self.assertEqual((entry.status_code, entry.error_type), (200, ""))
        self.assertGreaterEqual(entry.response_time_ms, 0)

    def test_invalid_input_is_logged(self):
        self.post({"question": ""})
        self.assertEqual(QueryLog.objects.get().error_type, "invalid_input")

    @patch("rag.views.answer", side_effect=LimitReached("Daily limit reached"))
    def test_rate_limit_is_logged(self, _):
        self.assertEqual(self.post({"question": "hi"}).status_code, 429)
        self.assertEqual(QueryLog.objects.get().error_type, "rate_limited")

    @patch("rag.views.answer", side_effect=TimeoutError("model timed out"))
    def test_generation_error_records_exception_type(self, _):
        with self.assertLogs("rag.views", level="ERROR"):
            self.assertEqual(self.post({"question": "hi"}).status_code, 502)
        entry = QueryLog.objects.get()
        self.assertEqual((entry.status_code, entry.error_type), (502, "TimeoutError"))
        self.assertTrue(entry.is_failure)


class PerformanceDashboardTests(TestCase):
    url = reverse("admin:rag_querylog_performance")

    def test_requires_staff_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("admin:login"), response["Location"])

    def test_staff_without_view_permission_is_denied(self):
        self.client.force_login(User.objects.create_user("staff", password="x", is_staff=True))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_renders_metrics_for_admin(self):
        log(100)
        log(300)
        log(800, 502, "RuntimeError")
        self.client.force_login(User.objects.create_superuser("admin", password="x"))
        response = self.client.get(self.url, {"days": 7})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["days"], 7)
        self.assertEqual(response.context["summary"]["failed"], 1)
        self.assertEqual(response.context["summary"]["failure_rate"], 33.3)
        self.assertEqual(response.context["summary"]["avg_ms"], 400.0)
        self.assertEqual(len(response.context["history"]), 7)
        self.assertContains(response, "RuntimeError")

    def test_invalid_range_falls_back_to_default(self):
        self.client.force_login(User.objects.create_superuser("admin", password="x"))
        response = self.client.get(self.url, {"days": "abc"})
        self.assertEqual(response.context["days"], 30)

    def test_changelist_links_to_dashboard(self):
        self.client.force_login(User.objects.create_superuser("admin", password="x"))
        response = self.client.get(reverse("admin:rag_querylog_changelist"))
        self.assertContains(response, self.url)


def fake_ingest(name, force, stdout, stderr):
    """Stands in for the ingest command: re-embeds the first web source, fails the second."""
    web = Source.objects.filter(url__startswith="https://ftc.gov").get()
    Chunk.objects.create(source=web, position=0, text="fresh", embedding=[1, 0, 0])
    stdout.write(f"ingested: {web.title} (1 chunks)\n")
    stderr.write("SKIP (fetch failed): https://down.example/\n")


class ReingestAdminTests(TestCase):
    url = reverse("admin:rag_source_reingest")

    def setUp(self):
        self.client.force_login(User.objects.create_superuser("admin", password="x"))
        self.web = Source.objects.create(title="FTC", publisher="FTC", url="https://ftc.gov/a",
                                         content_hash="old")
        self.down = Source.objects.create(title="Down", publisher="X", url="https://down.example/")
        self.upload = Source.objects.create(title="Upload", publisher="Me",
                                            url=f"{UPLOAD_URL_PREFIX}abc")
        for s in (self.web, self.down, self.upload):
            Chunk.objects.create(source=s, position=0, text="stale", embedding=[0, 1, 0])

    def test_changelist_links_to_reingest(self):
        self.assertContains(self.client.get(reverse("admin:rag_source_changelist")), self.url)

    def test_get_asks_for_confirmation_without_clearing(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Yes, clear and re-ingest")
        self.assertEqual(response.context["chunk_count"], 2)
        self.assertEqual(Chunk.objects.count(), 3)

    @patch("rag.ingestion.call_command")
    def test_post_without_confirm_does_nothing(self, cmd):
        self.client.post(self.url)
        cmd.assert_not_called()
        self.assertEqual(Chunk.objects.count(), 3)

    @patch("rag.ingestion.call_command", side_effect=fake_ingest)
    def test_confirm_clears_and_force_reingests(self, cmd):
        response = self.client.post(self.url, {"confirm": "yes"}, follow=True)
        self.assertEqual(cmd.call_args.args, ("ingest",))
        self.assertTrue(cmd.call_args.kwargs["force"])
        self.assertEqual(list(self.web.chunks.values_list("text", flat=True)), ["fresh"])
        self.assertFalse(self.down.chunks.exists())
        self.assertEqual(self.upload.chunks.get().text, "stale")
        self.assertContains(response, "Cleared 2 chunks and re-ingested 1 sources (1 new chunks)")
        self.assertContains(response, "https://down.example/")

    @patch("rag.ingestion.call_command", side_effect=RuntimeError("model download failed"))
    def test_crash_keeps_existing_knowledge_base(self, _):
        response = self.client.post(self.url, {"confirm": "yes"}, follow=True)
        self.assertContains(response, "model download failed")
        self.assertEqual(Chunk.objects.filter(text="stale").count(), 3)
        self.web.refresh_from_db()
        self.assertEqual(self.web.content_hash, "old")

    def test_staff_without_permissions_is_denied(self):
        self.client.force_login(User.objects.create_user("staff", password="x", is_staff=True))
        self.assertEqual(self.client.post(self.url, {"confirm": "yes"}).status_code, 403)
        self.assertEqual(Chunk.objects.count(), 3)


class ClearAdminTests(TestCase):
    url = reverse("admin:rag_source_clear")

    def setUp(self):
        self.client.force_login(User.objects.create_superuser("admin", password="x"))
        self.web = Source.objects.create(title="FTC", publisher="FTC", url="https://ftc.gov/a",
                                         content_hash="old", last_ingested=timezone.now())
        self.upload = Source.objects.create(title="Upload", publisher="Me",
                                            url=f"{UPLOAD_URL_PREFIX}abc")
        for s in (self.web, self.upload):
            Chunk.objects.create(source=s, position=0, text="stale", embedding=[0, 1, 0])

    def test_changelist_links_to_clear(self):
        self.assertContains(self.client.get(reverse("admin:rag_source_changelist")), self.url)

    def test_get_asks_for_confirmation_without_clearing(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Yes, clear")
        self.assertNotContains(response, "Yes, clear and re-ingest")
        self.assertEqual(Chunk.objects.count(), 2)

    def test_post_without_confirm_does_nothing(self):
        self.client.post(self.url)
        self.assertEqual(Chunk.objects.count(), 2)

    @patch("rag.ingestion.call_command")
    def test_confirm_clears_web_chunks_only_without_ingesting(self, cmd):
        response = self.client.post(self.url, {"confirm": "yes"}, follow=True)
        cmd.assert_not_called()
        self.assertFalse(self.web.chunks.exists())
        self.assertTrue(self.upload.chunks.exists())
        self.assertTrue(Source.objects.filter(pk=self.web.pk).exists())
        self.web.refresh_from_db()
        self.assertEqual((self.web.content_hash, self.web.last_ingested), ("", None))
        self.assertContains(response, "Cleared 1 chunks")

    def test_staff_without_permissions_is_denied(self):
        self.client.force_login(User.objects.create_user("staff", password="x", is_staff=True))
        self.assertEqual(self.client.post(self.url, {"confirm": "yes"}).status_code, 403)
        self.assertEqual(Chunk.objects.count(), 2)
