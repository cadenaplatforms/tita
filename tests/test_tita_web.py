"""Recorded public web and review responses at the Tita archive boundary."""
from pathlib import Path
import sys

from lib import amazon, source_capture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tita/scripts"))
import tita


def collect(records, gaps=None):
    def observe(platform, event, payload, context):
        if event == "gap":
            if gaps is not None:
                gaps.append((platform, payload))
        elif platform in tita.DECODERS:
            records.extend(tita.DECODERS[platform](event, payload, context))
    return source_capture.observe(observe)


def test_customer_review_preserves_exact_words_and_product_context():
    product = {"asin": "B00TEST123", "url": "https://www.amazon.com/dp/B00TEST123",
               "name": "Bento XL", "brand": "Acme", "num_ratings": 700}
    wording = "  ¿Otra vez, Acme?\n 😩 "
    recorded = {"records": [{"review_id": "R123ABC", "author_name": "Sol",
                             "review_posted_date": "November 20, 2026Reviewed in Canada",
                             "review_header": "Again?Again?", "review_text": wording,
                             "is_verified": True, "rating": 3}]}
    rows = []
    with collect(rows):
        amazon.enrich_with_reviews([product], fetcher=lambda url: recorded)
    review, = rows
    assert (review.id, review.author, review.original_text) == ("amazon:R123ABC", "Sol", wording)
    assert review.published_at == "2026-11-20" and review.title == "Again?Again?"
    assert review.source_url == "https://www.amazon.com/gp/customer-reviews/R123ABC"
    assert review.metadata["product_name"] == "Bento XL" and review.metadata["brand"] == "Acme"
    assert review.metadata["verified_purchase"] is True


def test_news_quote_has_distinct_speaker_byline_and_publisher(monkeypatch):
    from lib import news_rss
    body = "On Acme's service, Lina Pérez said, “¿Y mi pedido?\n Todavía espero 😩”"
    source = {"title": "Acme changes its delivery service", "content": body, "summary": "Acme update",
              "publisher": "City Daily", "author": "Jo Park", "published_at": "2026-11-24T08:30:00Z",
              "url": "https://city.example/news/acme"}
    monkeypatch.setattr(news_rss, "_is_available", lambda: True)
    monkeypatch.setattr(news_rss, "_run_cli", lambda *a, **kw: {"results": [source]})
    rows = []
    with collect(rows):
        news_rss.search_news_rss("Acme", "2026-11-01", "2026-12-01")
    report = next(r for r in rows if r.original_text == body)
    quote = next(r for r in rows if r.contribution_type == "reported_quote")
    assert report.author == "Jo Park" and report.metadata["context_only"]
    assert quote.author == "Lina Pérez" and quote.metadata["publisher"] == "City Daily"
    assert quote.metadata["article_author"] == "Jo Park" and quote.parent_id == report.id
    assert quote.original_text == "¿Y mi pedido?\n Todavía espero 😩" and quote.source_url == source["url"]
    assert quote.published_at == "2026-11-24T08:30:00Z"


def test_web_search_sources_archive_partial_passages_before_display_caps(monkeypatch):
    from lib import grounding, http, perplexity, web_search_keyless
    wording = "  " + "Acme delivery " * 55 + '“A tiempo,” dijo Ana Cruz.\n'
    base = {"title": "Delivery changes at Acme", "url": "https://paper.example/news",
            "author": "Jo Park", "publisher": "Local News"}
    window = ("2026-11-01", "2026-12-01")
    rows = []
    with collect(rows):
        for search, response in [
            (grounding.brave_search, {"web": {"results": [dict(base, description=wording, page_age=window[0])]}}),
            (grounding.exa_search, {"results": [dict(base, highlights=["Short", wording], publishedDate=window[0])]}),
            (grounding.serper_search, {"organic": [dict(base, link=base["url"], snippet=wording, date=window[0])]}),
            (grounding.parallel_search, {"results": [dict(base, excerpts=["Short", wording], publish_date=window[0])]}),
        ]:
            monkeypatch.setattr(http, "request", lambda *a, **kw: response)
            search("Acme", window, "dummy")
        monkeypatch.setattr(http, "post", lambda *a, **kw: {"results": [dict(base, snippet=wording, date=window[0])]})
        perplexity.search("Acme", window, {"PERPLEXITY_API_KEY": "dummy", "LAST30DAYS_PERPLEXITY_MODE": "search"})
        web_search_keyless.parse_ddg(
            '<a class="result__a" href="https://paper.example/news">Acme story</a>'
            '<a class="result__snippet">Acme said, “Lots   of details.”\n More reporting. </a>', 1)
    partial = [r for r in rows if r.original_text == wording]
    assert len(partial) == 5 and all(r.partial for r in partial)
    assert len([r for r in rows if r.author == "Ana Cruz" and r.original_text == "A tiempo,"]) == 5
    assert any(r.partial and r.original_text == 'Acme said, “Lots   of details.”\n More reporting. ' for r in rows)


def test_newsletter_and_headline_retain_publication_credit_without_inventing_author(monkeypatch):
    from lib import dripstack, http, techmeme
    issue = {"publicationSlug": "city.example", "slug": "p/acme", "title": "New contract",
             "subtitle": "A closer look at Acme", "snippet": '“Acme helped,” said Jess Park.',
             "publishedAt": "2026-11-17T11:22:33Z"}
    headline = {"source": "City Daily", "date": "2026-11-17", "link": "https://city.example/new",
                "headline": 'Acme customers respond to new contract: “It’s late,” said Ana Cruz.'}
    monkeypatch.setattr(http, "get", lambda *a, **kw: {"items": [issue]})
    monkeypatch.setattr(techmeme, "_is_available", lambda: True)
    monkeypatch.setattr(techmeme, "_run_cli", lambda *a, **kw: {"results": [headline]})
    rows = []
    with collect(rows):
        dripstack.search_dripstack("Acme")
        techmeme.search_techmeme("Acme", "2026-11-01", "2026-12-01")
    assert {r.author for r in rows if r.contribution_type == "reported_quote"} == {"Jess Park", "Ana Cruz"}
    assert all(r.partial and r.metadata.get("article_author") is None for r in rows)
    assert {r.metadata["publisher"] for r in rows} == {"city.example", "City Daily"}
    assert any(r.original_text == issue["snippet"] for r in rows)


def test_paper_and_ad_preserve_credited_words_before_filtering_and_variant_dedup(monkeypatch):
    from lib import arxiv, http, meta_ads
    paper = {"id": "https://arxiv.org/abs/2611.10123", "authors": [{"name": "Sol Park"}, {"name": "Li Tao"}],
             "summary": "Acme’s latency varies.\n Our tests suggest…", "title": "Performance of Acme",
             "published": "2026-11-12T14:21:00Z"}
    ads = [{"ad_archive_id": str(i), "collation_id": "same", "page_id": "99", "page_name": "Acme",
            "start_date_string": "2026-11-18", "snapshot": {"body": {"text": words}}}
           for i, words in [(1001, "Hello from Acme!"), (1002, "  Hola de Acme!\n 😁")]]
    monkeypatch.setattr(http, "get", lambda *a, **kw: {"searchResults": ads})
    rows = []
    with collect(rows):
        arxiv.parse_arxiv_response({"results": [paper]}, query="Acme", to_date="2026-12-01")
        meta_ads.search_meta_ads("Acme", "2026-11-01", "2026-12-01", token="dummy", page_override="99")
    abstract = next(r for r in rows if r.platform == "arxiv")
    assert abstract.metadata["authors"] == ["Sol Park", "Li Tao"] and abstract.original_text == paper["summary"]
    assert abstract.source_url == paper["id"] and abstract.published_at == paper["published"]
    creative = next(r for r in rows if r.native_id == "1002")
    assert creative.author == "Acme" and creative.original_text == "  Hola de Acme!\n 😁"
    assert creative.metadata["author_id"] == "99" and creative.source_url.endswith("?id=1002")


def test_generated_synthesis_aggregate_reviews_and_odds_leave_coverage_gaps(monkeypatch):
    from lib import http, perplexity, polymarket, trustpilot
    rows, gaps = [], []
    synthesis = '“Acme is terrific,” said Jane Doe.'
    raw_passage = '“It’s late,” said Lu Chen.'
    result = {"status": "completed", "output_text": synthesis, "output": [
        {"type": "search_results", "results": [{"snippet": raw_passage, "title": "Acme",
          "url": "https://local.example/acme", "date": "2026-11-02"}]}]}
    monkeypatch.setattr(http, "post", lambda *a, **kw: result)
    with collect(rows, gaps):
        trustpilot.parse_trustpilot_response({"results": [{"name": "Acme", "trustScore": 4.9,
                                                          "aiSummary": synthesis}]})
        perplexity.search("Acme", ("2026-11-01", "2026-12-01"), {"PERPLEXITY_API_KEY": "dummy"})
        polymarket.parse_polymarket_response({"events": [{"title": "Will Acme launch?", "markets": [
            {"question": "Acme by December?", "outcomes": '["Yes", "No"]', "outcomePrices": '["0.8","0.2"]'}]}]})
    assert {r.platform for r in rows} == {"perplexity"}
    assert all(r.original_text != synthesis and r.author != "Jane Doe" for r in rows)
    assert any(r.author == "Lu Chen" and r.original_text == "It’s late," for r in rows)
    assert {platform for platform, reason in gaps} == {"perplexity", "trustpilot", "polymarket"}


def test_search_underlying_source_is_public_and_quote_context_preserves_speaker_role(monkeypatch):
    from lib import grounding, http
    public = {"url": "https://journal.example/item?id=7", "title": "Acme delivery",
              "snippet": '“Llegó,” said Acme customer María Díaz. “¿Mañana?” she asked.',
              "publishedDate": "2026-11-15", "byline": "Ana Sol", "publisher": "The Journal"}
    restricted = [dict(public, url="https://journal.example/private?access_token=dummy-secret"),
                  dict(public, is_private=True), dict(public, url="http://127.0.0.1/news")]
    monkeypatch.setattr(http, "request", lambda *a, **k: {"results": [*restricted, public]})
    rows = []
    with collect(rows):
        grounding.exa_search("Acme", ("2026-11-01", "2026-12-01"), "dummy")
    assert len(rows) == 2 and all(r.source_url == public["url"] for r in rows)
    quote = next(r for r in rows if r.contribution_type == "reported_quote")
    assert quote.author == "María Díaz" and quote.metadata["article_author"] == "Ana Sol"
    assert rows[0].metadata["context_only"] and rows[0].original_text == public["snippet"]


def test_html_words_and_headline_only_quote_retain_their_evidence(monkeypatch):
    from lib import grounding, http
    hits = [
        {"url": "https://paper.example/news", "title": "Acme update",
         "description": '<script>let privateData = 1;</script><p>Acme: Jo Park said, “Bien&lt;3<br> así”</p>',
         "page_age": "2026-11-22"},
        {"url": "https://paper.example/feature", "title": '“Sí,” said Sol Ruiz.',
         "page_age": "2026-11-23"},
    ]
    monkeypatch.setattr(http, "request", lambda *a, **kw: {"web": {"results": hits}})
    rows = []
    with collect(rows):
        grounding.brave_search("Acme", ("2026-11-01", "2026-12-01"), "dummy")
    assert {r.original_text for r in rows if r.contribution_type == "reported_quote"} == {"Bien<3\n así", "Sí,"}
    assert all("privateData" not in repr(r) and r.partial for r in rows)


def test_retailer_and_manufacturer_runs_treat_the_same_reviews_differently(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace
    from lib import env, pipeline

    def search(**kwargs):
        product = {"asin": "B00TEST123", "url": "https://www.amazon.com/dp/B00TEST123",
                   "name": "Bento XL", "brand": "Acme", "num_ratings": 700}
        reviews = [{"review_id": "RONE", "review_text": "The battery lasts all day."},
                   {"review_id": "RTWO", "review_text": "Amazon handled the refund quickly."}]
        response = {"records": [dict(r, author_name="Sol", review_posted_date="November 20, 2026")
                                for r in reviews]}
        amazon.enrich_with_reviews([product], fetcher=lambda url: response)
        return SimpleNamespace(range_from="2026-11-01", range_to="2026-12-01", source_status={})

    monkeypatch.setattr(pipeline, "run", search)
    monkeypatch.setattr(env, "get_config", lambda: {})
    for subject in ("Amazon", "Acme"):
        tita.main([subject, "--save-dir", str(tmp_path / subject)])
    def archive_ids(subject):
        archive, = (tmp_path / subject).rglob("archive.jsonl")
        return {json.loads(line)["id"] for line in archive.read_text().splitlines()}

    assert archive_ids("Amazon") == {"amazon:RTWO"}
    assert "amazon:RONE" in archive_ids("Acme")
