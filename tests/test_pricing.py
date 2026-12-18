"""A project's dollar cost: Bedrock prices read from the AWS Price List (mocked here), matched to model ids, and
applied to its tokens per model and per token type."""

import json
import time

import pytest

from desktop.factory_api import FactoryApi
from factory import pricing, store


def product(model, usage_type, inference, usd, unit="1K tokens", description=""):
    """One entry as the Price List's GetProducts returns it: a JSON string."""
    return json.dumps({
        "product": {"attributes": {"model": model, "usagetype": usage_type, "inferenceType": inference, "regionCode": "us-west-2"}},
        "terms": {"OnDemand": {"T1": {"priceDimensions": {"D1": {
            "unit": unit, "description": description or f"{inference} for {model}", "pricePerUnit": {"USD": str(usd)}}}}}}})


PRODUCTS = [
    product("Claude Sonnet 4.5", "USW2-Claude-Sonnet-4.5-input-tokens", "Input tokens", 0.003),
    product("Claude Sonnet 4.5", "USW2-Claude-Sonnet-4.5-output-tokens", "Output tokens", 0.015),
    product("Claude Sonnet 4.5", "USW2-Claude-Sonnet-4.5-cache-read-input-tokens", "Cache read input tokens", 0.0003),
    product("Claude Sonnet 4.5", "USW2-Claude-Sonnet-4.5-cache-write-input-tokens", "Cache write input tokens", 0.00375),
    product("Claude Sonnet 4.5", "USW2-Claude-Sonnet-4.5-cache-write-1h-input-tokens", "Cache write 1h input tokens", 0.006),
    product("Claude Sonnet 4.5", "USW2-Claude-Sonnet-4.5-batch-input-tokens", "Batch input tokens", 0.0015),
    product("Claude Sonnet 4.5", "Global-USW2-Claude-Sonnet-4.5-input-tokens", "Input tokens", 0.0027),
    product("Claude Sonnet 4", "USW2-Claude-Sonnet-4-input-tokens", "Input tokens", 3.3, unit="1M tokens"),
    product("Claude Sonnet 4", "USW2-Claude-Sonnet-4-output-tokens", "Output tokens", 16.5, unit="1M tokens"),
    product("Claude Opus 4.1", "USW2-Claude-Opus-4.1-input-tokens", "Input tokens", 0.015),
    product("Claude Opus 4.1", "USW2-Claude-Opus-4.1-output-tokens", "Output tokens", 0.075),
    product("Llama 3 70B Instruct", "USW2-Llama3-70B-input-tokens", "Input tokens", 0.00265),
    product("Titan Image Generator", "USW2-TitanImage-images", "Images", 0.01, unit="Image"),
]


@pytest.fixture
def prices():
    return pricing.build_prices(PRODUCTS)


def test_the_price_list_gives_dollars_per_million_tokens_by_model_and_token_type(prices):
    assert prices["Claude Sonnet 4.5"] == pytest.approx({"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75,
                                                          "cache_write_1h": 6.0})
    assert prices["Claude Sonnet 4.5 (global)"] == pytest.approx({"input": 2.7})
    assert prices["Claude Sonnet 4"] == pytest.approx({"input": 3.3, "output": 16.5})      # priced per million already
    assert "Titan Image Generator" not in prices                                           # not tokens


def test_prices_are_fetched_from_every_bedrock_service_in_the_price_list_for_the_region():
    asked = []

    class Paginator:
        def __init__(self, op):
            self.op = op

        def paginate(self, **kwargs):
            asked.append((self.op, kwargs))
            if self.op == "describe_services":
                return [{"Services": [{"ServiceCode": "AmazonBedrock"}, {"ServiceCode": "AmazonEC2"}]},
                        {"Services": [{"ServiceCode": "AmazonBedrockFoundationModels"}]}]
            return [{"PriceList": PRODUCTS[:2]}] if kwargs["ServiceCode"] == "AmazonBedrock" else [{"PriceList": PRODUCTS[7:9]}]

    class Client:
        def get_paginator(self, op):
            return Paginator(op)

    found = pricing.fetch_prices("us-west-2", client=Client())
    assert set(found) == {"Claude Sonnet 4.5", "Claude Sonnet 4"}
    codes = [kwargs["ServiceCode"] for op, kwargs in asked if op == "get_products"]
    assert codes == ["AmazonBedrock", "AmazonBedrockFoundationModels"]
    assert all(kwargs["Filters"] == [{"Type": "TERM_MATCH", "Field": "regionCode", "Value": "us-west-2"}]
               for op, kwargs in asked if op == "get_products")


@pytest.mark.parametrize("model_id, name", [
    ("us.anthropic.claude-sonnet-4-5-20250929-v1:0", "Claude Sonnet 4.5"),
    ("anthropic.claude-sonnet-4-5-20250929-v1:0", "Claude Sonnet 4.5"),
    ("global.anthropic.claude-sonnet-4-5-20250929-v1:0", "Claude Sonnet 4.5 (global)"),
    ("arn:aws:bedrock:us-west-2:123456789012:inference-profile/us.anthropic.claude-sonnet-4-20250514-v1:0", "Claude Sonnet 4"),
    ("us.anthropic.claude-opus-4-1-20250805-v1:0", "Claude Opus 4.1"),
    ("meta.llama3-70b-instruct-v1:0", "Llama 3 70B Instruct"),
    ("us.anthropic.claude-opus-4-5-20251101-v1:0", None),         # not in the list: not priced as Opus 4.1 or Sonnet 4.5
    ("openai.gpt-oss-120b-1:0", None),
])
def test_a_model_id_finds_its_price_list_entry(prices, model_id, name):
    assert pricing.match(model_id, prices) == name


def test_cost_charges_each_token_type_at_its_own_price():
    price = {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75}
    # input_tokens is all input: 1M of it neither read from nor written to the cache
    usage = {"input_tokens": 4_000_000, "cache_read_tokens": 2_000_000, "cache_write_tokens": 1_000_000, "output_tokens": 100_000}
    assert pricing.cost(usage, price) == pytest.approx(3.0 + 0.6 + 3.75 + 1.5)
    # no cache prices: cached tokens are charged as input
    assert pricing.cost(usage, {"input": 3.0, "output": 15.0}) == pytest.approx(12.0 + 1.5)


# Claude Opus 5.5 in us-east-1 as the Price List gives it (regional and global), with its 1-hour cache writes.
OPUS_PRODUCTS = [
    product("Claude Opus 5.5", "USE1-Claude-Opus-5.5-input-tokens", "Input tokens", 5.5, unit="1M tokens"),
    product("Claude Opus 5.5", "USE1-Claude-Opus-5.5-output-tokens", "Output tokens", 27.5, unit="1M tokens"),
    product("Claude Opus 5.5", "USE1-Claude-Opus-5.5_cache_write_tokens_standard", "Cache write input tokens", 5.5, unit="1M tokens"),
    product("Claude Opus 5.5", "USE1-Claude-Opus-5.5_cache_write_tokens_1h_standard", "Cache write input tokens", 8.8, unit="1M tokens"),
    product("Claude Opus 5.5", "USE1-Global-Claude-Opus-5.5_cache_write_tokens_standard", "Cache write input tokens", 5.0, unit="1M tokens"),
    product("Claude Opus 5.5", "USE1-Global-Claude-Opus-5.5_cache_write_tokens_1h_standard", "Cache write input tokens", 8.0, unit="1M tokens"),
    product("Claude Opus 5.5", "USE1-Global-Claude-Opus-5.5-input-tokens", "Input tokens", 5.0, unit="1M tokens"),
]


def test_1_hour_cache_writes_are_read_from_the_price_list_as_their_own_token_type():
    prices = pricing.build_prices(OPUS_PRODUCTS)
    assert prices["Claude Opus 5.5"] == pytest.approx({"input": 5.5, "output": 27.5, "cache_write": 5.5, "cache_write_1h": 8.8})
    assert prices["Claude Opus 5.5 (global)"] == pytest.approx({"input": 5.0, "cache_write": 5.0, "cache_write_1h": 8.0})
    # a 1-hour price of anything but a cache write is still not an on-demand token price
    assert pricing._token_type("Input tokens USE1-Model-input-tokens-1h") is None


def test_1_hour_cache_writes_are_charged_at_the_1_hour_price_and_5_minute_ones_at_the_5_minute_price():
    price = {"input": 5.5, "output": 27.5, "cache_read": 0.55, "cache_write": 5.5, "cache_write_1h": 8.8}
    # 3M cache writes, 1M of them for an hour: 2M at $5.50 and 1M at $8.80
    usage = {"input_tokens": 3_000_000, "cache_write_tokens": 3_000_000, "cache_write_1h_tokens": 1_000_000, "output_tokens": 0}
    assert pricing.cost(usage, price) == pytest.approx(2 * 5.5 + 8.8)
    # a record without the split (made before it was kept) is all 5-minute writes, as it always was
    old = {"input_tokens": 3_000_000, "cache_write_tokens": 3_000_000, "output_tokens": 0}
    assert pricing.cost(old, price) == pytest.approx(3 * 5.5)
    assert pricing.cost({**old, "cache_write_1h_tokens": 0}, price) == pricing.cost(old, price)
    # a model with no 1-hour price in the Price List: its 1-hour writes take the 5-minute price
    no_1h = {key: usd for key, usd in price.items() if key != "cache_write_1h"}
    assert pricing.cost(usage, no_1h) == pytest.approx(3 * 5.5)
    # and with no cache write price at all, the input price
    assert pricing.cost(usage, {"input": 5.5, "output": 27.5}) == pytest.approx(3 * 5.5)


def test_a_projects_spend_counts_its_1_hour_cache_writes_apart():
    prices = pricing.build_prices(OPUS_PRODUCTS)
    opus, glob = "us.anthropic.claude-opus-5-5-v1:0", "global.anthropic.claude-opus-5-5-v1:0"
    records = [
        {"day": "2026-10-01", "model_id": opus, "input_tokens": 2_000_000, "output_tokens": 0,
         "cache_write_tokens": 2_000_000, "cache_write_1h_tokens": 1_000_000},
        {"day": "2026-10-02", "model_id": glob, "input_tokens": 1_000_000, "output_tokens": 0,
         "cache_write_tokens": 1_000_000, "cache_write_1h_tokens": 1_000_000},
    ]
    month = {"month": "2026-10", "input_tokens": 4_000_000, "output_tokens": 0,
             "cache_write_tokens": 4_000_000, "cache_write_1h_tokens": 3_000_000}       # 1M 1-hour writes from before records by model
    summary = pricing.summarize(records, prices, month, opus, "2026-10-02")
    assert [d["cost"] for d in summary["days"]] == pytest.approx([0.0, 5.5 + 8.8, 8.0])
    by_model = {m["model_id"]: m for m in summary["models"]}
    assert by_model[opus]["cache_write_1h_tokens"] == 2_000_000
    assert by_model[opus]["cost"] == pytest.approx(5.5 + 2 * 8.8)
    assert summary["total"] == pytest.approx(5.5 + 2 * 8.8 + 8.0)


def test_a_projects_spend_by_day_and_model(prices):
    sonnet, opus, unknown = ("us.anthropic.claude-sonnet-4-5-20250929-v1:0", "us.anthropic.claude-opus-4-1-20250805-v1:0",
                             "us.example.mystery-1-v1:0")
    records = [
        {"day": "2026-09-30", "model_id": sonnet, "input_tokens": 1_000_000, "output_tokens": 0},      # last month: a day, not the total
        {"day": "2026-10-01", "model_id": sonnet, "input_tokens": 2_000_000, "output_tokens": 100_000,
         "cache_read_tokens": 1_000_000, "cache_write_tokens": 0},
        {"day": "2026-10-01", "model_id": opus, "input_tokens": 100_000, "output_tokens": 10_000},
        {"day": "2026-10-02", "model_id": unknown, "input_tokens": 500_000, "output_tokens": 500_000},
    ]
    month = {"month": "2026-10", "input_tokens": 2_100_000 + 500_000 + 1_000_000, "output_tokens": 610_000,
             "cache_read_tokens": 1_000_000, "cache_write_tokens": 0}       # 1M input from before tokens were kept by model
    summary = pricing.summarize(records, prices, month, sonnet, "2026-10-02")
    sonnet_day = 3.0 + 0.3 + 1.5               # 1M fresh, 1M cache read, 100k output
    opus_day = 1.5 + 0.75
    assert summary["days"] == [{"day": "2026-09-30", "cost": pytest.approx(3.0)},
                               {"day": "2026-10-01", "cost": pytest.approx(sonnet_day + opus_day)},
                               {"day": "2026-10-02", "cost": 0.0}]
    by_model = {m["model_id"]: m for m in summary["models"]}
    assert by_model[sonnet]["cost"] == pytest.approx(sonnet_day + 3.0) and by_model[sonnet]["name"] == "Claude Sonnet 4.5"
    assert by_model[sonnet]["input_tokens"] == 3_000_000
    assert by_model[opus]["cost"] == pytest.approx(opus_day)
    assert by_model[unknown] == {**by_model[unknown], "priced": False, "cost": 0.0}
    assert summary["unpriced"] == [unknown]
    assert summary["total"] == pytest.approx(sonnet_day + 3.0 + opus_day)
    assert [m["model_id"] for m in summary["models"]] == [sonnet, opus, unknown]       # most spent first
    assert summary["partial"] is True                                                    # it leaves the unknown model out


def test_no_model_with_a_price_means_no_dollar_total_not_zero(prices):
    records = [{"day": "2026-10-01", "model_id": "arn:aws:bedrock:us-west-2:1:application-inference-profile/abc",
                "input_tokens": 1_000_000, "output_tokens": 1000}]
    summary = pricing.summarize(records, prices, {"month": "2026-10"}, "openai.gpt-oss-120b-1:0", "2026-10-02")
    assert summary["total"] is None and summary["partial"] is False
    assert summary["unpriced"] == ["arn:aws:bedrock:us-west-2:1:application-inference-profile/abc"]


def test_one_runs_cost_is_none_for_a_model_with_no_price_not_zero(prices):
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000}
    assert pricing.run_cost(usage, "us.anthropic.claude-sonnet-4-5-20250929-v1:0", prices) == pytest.approx(3.0 + 1.5)
    assert pricing.run_cost(usage, "us.example.mystery-1-v1:0", prices) is None
    assert pricing.run_cost(usage, "", prices) is None


def test_the_price_list_is_read_in_the_background_and_never_holds_up_a_view():
    import threading
    release, done = threading.Event(), threading.Event()

    def fetch(region):
        release.wait(5)
        done.set()
        return {"Claude Sonnet 4.5": {"input": 3.0}}

    cache = pricing.PriceCache(fetch=fetch)
    with pytest.raises(RuntimeError, match="still being read"):
        cache.get("us-west-2")                   # returns at once, the read still running
    with pytest.raises(RuntimeError, match="still being read"):
        cache.get("us-west-2")                   # and isn't started twice
    release.set()
    assert done.wait(5)
    for _ in range(100):
        if cache.found:
            break
        time.sleep(0.01)
    assert cache.get("us-west-2") == {"Claude Sonnet 4.5": {"input": 3.0}}


def test_prices_are_kept_for_a_while_and_a_failure_is_not_retried_at_once(monkeypatch):
    calls, now = [], [1000.0]
    monkeypatch.setattr(pricing.time, "time", lambda: now[0])

    def fetch(region):
        calls.append(region)
        if len(calls) == 1:
            raise RuntimeError("AccessDenied")
        return {"Claude Sonnet 4.5": {"input": 3.0}}

    cache = pricing.PriceCache(fetch=fetch, background=False)
    with pytest.raises(RuntimeError, match="AccessDenied"):
        cache.get("us-west-2")
    with pytest.raises(RuntimeError):
        cache.get("us-west-2")                                  # not asked again yet
    assert len(calls) == 1
    now[0] += pricing.RETRY_SECONDS
    assert cache.get("us-west-2") == {"Claude Sonnet 4.5": {"input": 3.0}}
    now[0] += pricing.CACHE_SECONDS - 1
    cache.get("us-west-2")
    assert len(calls) == 2


def test_usage_is_kept_per_day_and_model(table):
    table.add_usage("demo", 1000, 100, cache_read_tokens=600, model_id="m1", day="2026-10-01")
    table.add_usage("demo", 500, 50, model_id="m1", day="2026-10-01")
    table.add_usage("demo", 200, 20, model_id="m2", day="2026-10-02")
    table.add_usage("demo", 300, 30, model_id="m1", day="2026-09-30")
    assert table.get_usage("demo", "2026-10")["input_tokens"] == 1700
    assert sorted(table.get_model_usage("demo", "2026-10-01"), key=lambda r: (r["day"], r["model_id"])) == [
        {"day": "2026-10-01", "model_id": "m1", "runs": 2, "input_tokens": 1500, "output_tokens": 150,
         "cache_read_tokens": 600, "cache_write_tokens": 0, "cache_write_1h_tokens": 0},
        {"day": "2026-10-02", "model_id": "m2", "runs": 1, "input_tokens": 200, "output_tokens": 20,
         "cache_read_tokens": 0, "cache_write_tokens": 0, "cache_write_1h_tokens": 0}]
    assert len(table.get_model_usage("demo", "2026-09-01")) == 3


def test_every_project_view_with_usage_has_a_dollar_total(table, price_list):
    price_list.update(pricing.build_prices(PRODUCTS))
    today = time.strftime("%Y-%m-%d", time.gmtime())
    store.put_project({"id": "demo", "repo_url": "https://github.com/o/r", "tracker": {"type": "github"},
                       "model_id": "us.anthropic.claude-sonnet-4-5-20250929-v1:0"}, new=True)
    table.add_usage("demo", 1_000_000, 100_000, model_id="us.anthropic.claude-sonnet-4-5-20250929-v1:0", day=today)
    view = FactoryApi._project_view(store.get_project("demo"), [])
    assert view["cost"]["total"] == pytest.approx(3.0 + 1.5)
    assert view["cost"]["days"][-1] == {"day": today, "cost": pytest.approx(4.5)} and len(view["cost"]["days"]) == 3
    assert [m["name"] for m in view["cost"]["models"]] == ["Claude Sonnet 4.5"]


def test_a_project_view_says_why_there_is_no_dollar_total(table, monkeypatch):
    monkeypatch.setattr(pricing, "PRICES", pricing.PriceCache(fetch=lambda region: (_ for _ in ()).throw(RuntimeError("AccessDenied")), background=False))
    store.put_project({"id": "demo", "repo_url": "https://github.com/o/r", "tracker": {"type": "github"}}, new=True)
    table.add_usage("demo", 1000, 100, model_id="m")
    cost = FactoryApi._project_view(store.get_project("demo"), [])["cost"]
    assert cost["total"] is None and "AccessDenied" in cost["error"]
