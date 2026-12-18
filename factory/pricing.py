"""What a project's tokens cost, in dollars, at the prices the AWS Price List API gives for Bedrock.

The Price List API (`pricing:GetProducts`) has one product per model, region and kind of token:
input, output, and the prompt cache's reads and writes (5-minute and 1-hour writes priced apart). `fetch_prices` reads every Bedrock service
code it lists for a region and keeps the on-demand prices, as dollars per million tokens, by the
model's name in the Price List ("Claude Sonnet 4.5"). `match` finds the entry for a Bedrock model id
("us.anthropic.claude-sonnet-4-5-20250929-v1:0") by the words and version numbers in the two, and
`cost` and `summarize` turn token counts into dollars. `PRICES` keeps what was read for a while, so
the Price List is asked a few times a day, not every time a view is drawn.

Usage counts `input_tokens` as all input, the cache reads and writes included (store.add_usage):
the part that is neither is charged at the input price, the rest at the cache prices (or the input
price, where the Price List has none for the model)."""

import datetime
import json
import re
import threading
import time

import boto3
from botocore.config import Config

TOKEN_TYPES = ("input", "output", "cache_read", "cache_write", "cache_write_1h")
# The counts a usage record keeps (store.USAGE_FIELDS). `cache_write_tokens` is every cache write;
# `cache_write_1h_tokens` the part of it written for an hour, absent from records made before it was kept.
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cache_write_1h_tokens")
PRICE_LIST_REGION = "us-east-1"      # one of the few regions the Price List API answers in; it covers every region
CACHE_SECONDS = 6 * 3600             # how long prices read from the Price List are used
RETRY_SECONDS = 600                  # after the Price List couldn't be read, how long before it is asked again
# Each Price List call waits at most this long; the reads run in the background (PriceCache), never in a view.
CLIENT_LIMITS = Config(connect_timeout=3, read_timeout=10, retries={"total_max_attempts": 2})
DAYS = 3                             # days of daily spend a breakdown shows
# Prices that aren't the plain on-demand price per token of a text model.
_SKIP = re.compile(r"batch|provisioned|reserved|commitment|flex|priority|latency|long[- ]?context|lctx|custom|"
                   r"train|storage|image|video|audio|speech|embedding|guardrail|knowledge|search")
# A cache write kept for an hour, which costs more than the default 5-minute one.
_ONE_HOUR = re.compile(r"1h|1[- ]?hour|one[- ]hour")
_REGIONAL_PREFIXES = {"us", "eu", "apac", "ap", "jp", "au", "ca", "us-gov", "global"}
_NOT_NAME = {"anthropic", "amazon", "aws", "meta", "model", "on", "demand"}      # words a Price List name may add


# ---- reading the Price List ------------------------------------------------

def _token_type(text: str) -> str | None:
    text = text.lower()
    if _SKIP.search(text):
        return None
    one_hour = bool(_ONE_HOUR.search(text))
    if "cache" in text:
        if "read" in text:
            return "cache_read"
        return ("cache_write_1h" if one_hour else "cache_write") if "write" in text else None
    if one_hour:
        return None
    if "output" in text:
        return "output"
    if "input" in text:
        return "input"
    return None


def _per_million(unit: str) -> float | None:
    """What a price per `unit` is multiplied by to be per million tokens; None for a unit that isn't tokens."""
    unit = unit.lower().replace(",", "")
    if re.search(r"\b1m\b|million", unit):
        return 1
    if re.search(r"\b1k\b|1000|thousand", unit):
        return 1000
    if "token" in unit:
        return 1_000_000
    return None


def parse_product(product: dict | str) -> tuple[str, str, float, str] | None:
    """One Price List product (as GetProducts returns it, a JSON string, or parsed) as
    (model name, token type, dollars per million tokens, usage type); None for anything else."""
    if isinstance(product, str):
        product = json.loads(product)
    attrs = (product.get("product") or {}).get("attributes") or {}
    name = attrs.get("model") or attrs.get("modelName") or attrs.get("titanModel") or ""
    usage_type = attrs.get("usagetype") or ""
    for term in ((product.get("terms") or {}).get("OnDemand") or {}).values():
        for dim in (term.get("priceDimensions") or {}).values():
            usd = (dim.get("pricePerUnit") or {}).get("USD")
            words = " ".join([attrs.get("inferenceType") or "", attrs.get("feature") or "", usage_type, dim.get("description") or ""])
            kind = _token_type(words)
            scale = _per_million(f"{dim.get('unit') or ''} {dim.get('description') or ''}")
            if name and usd not in (None, "") and kind and scale:
                return name, kind, float(usd) * scale, usage_type
    return None


def build_prices(products: list) -> dict[str, dict]:
    """Price List products as {model name: {token type: dollars per million tokens}}. The regional price is
    kept over a cross-region (global) one, which is under "<name> (global)"."""
    prices: dict[str, dict] = {}
    for product in products:
        found = parse_product(product)
        if not found:
            continue
        name, kind, usd, usage_type = found
        if "global" in usage_type.lower():
            name = f"{name} (global)"
        prices.setdefault(name, {}).setdefault(kind, usd)
    return {name: kinds for name, kinds in prices.items() if "input" in kinds or "output" in kinds}


def fetch_prices(region: str, client=None) -> dict[str, dict]:
    """Bedrock's on-demand prices in `region`, read from the AWS Price List API (see build_prices)."""
    client = client or boto3.client("pricing", region_name=PRICE_LIST_REGION, config=CLIENT_LIMITS)
    codes = [s["ServiceCode"] for page in client.get_paginator("describe_services").paginate()
             for s in page.get("Services") or [] if "bedrock" in s["ServiceCode"].lower()] or ["AmazonBedrock"]
    products = []
    for code in codes:
        pages = client.get_paginator("get_products").paginate(
            ServiceCode=code, Filters=[{"Type": "TERM_MATCH", "Field": "regionCode", "Value": region}])
        products.extend(item for page in pages for item in page.get("PriceList") or [])
    return build_prices(products)


# ---- matching a model id to a Price List name --------------------------------

def _words(text: str) -> list[str]:
    """Lowercase words and numbers, letters and digits apart ("llama3" is "llama", "3"), and a version
    written in two parts read as one: "4-5", "4.5" and "4 5" are all "4.5"."""
    parts = re.findall(r"[a-z]+|\d+", text.lower())
    words: list[str] = []
    for part in parts:
        if part.isdigit() and words and words[-1].isdigit() and len(part) == 1 and len(words[-1]) <= 2:
            words[-1] = f"{words[-1]}.{part}"
        else:
            words.append(part)
    return words


def model_words(model_id: str) -> list[str]:
    """The words of a Bedrock model id that name the model: no ARN, cross-region prefix, provider,
    release date or version suffix."""
    name = model_id.rsplit("/", 1)[-1]
    segments = name.split(".")
    if len(segments) > 2 and segments[0] in _REGIONAL_PREFIXES:
        segments = segments[1:]
    if len(segments) > 1:
        segments = segments[1:]                       # the provider: "anthropic", "amazon", "meta"
    name = ".".join(segments)
    name = re.sub(r"(-v\d+(:\d+)?|-\d+:\d+|:\d+)$", "", name)
    name = re.sub(r"-\d{8}", "", name)
    return _words(name)


def match(model_id: str, prices: dict) -> str | None:
    """The Price List name in `prices` that is the model `model_id` names, or None. Every word of the name
    must be in the id, and the version numbers must be the same; of those, the one with the most words
    in common. A "global." model id takes the cross-region price where the Price List has one."""
    wanted = model_words(model_id)
    if not wanted:
        return None
    numbers = {w for w in wanted if not w.isalpha()}
    best, score = None, (0, 0)
    for name in prices:
        if name.endswith(" (global)"):
            continue
        words = [w for w in _words(name) if w not in _NOT_NAME]
        if {w for w in words if not w.isalpha()} != numbers or not set(words) <= set(wanted):
            continue
        common = len(set(words) & set(wanted))
        if common and (common, -len(words)) > score:
            best, score = name, (common, -len(words))
    if best and model_id.rsplit("/", 1)[-1].startswith("global.") and f"{best} (global)" in prices:
        return f"{best} (global)"
    return best


# ---- dollars ---------------------------------------------------------------

def cost(usage: dict, price: dict) -> float:
    """Dollars for `usage` (counts as store.add_usage keeps them) at `price` (dollars per million tokens by token type).
    Cache writes are 5-minute ones except the `cache_write_1h_tokens` of them (none in records from before it was
    kept), which take the 1-hour price, or the 5-minute one where the Price List has no 1-hour price for the model."""
    read, write = usage.get("cache_read_tokens") or 0, usage.get("cache_write_tokens") or 0
    write_1h = min(write, usage.get("cache_write_1h_tokens") or 0)
    fresh = max(0, (usage.get("input_tokens") or 0) - read - write)
    rate_in = price.get("input") or 0
    rate_write = price.get("cache_write", rate_in)
    return (fresh * rate_in + (usage.get("output_tokens") or 0) * (price.get("output") or 0)
            + read * price.get("cache_read", rate_in) + (write - write_1h) * rate_write
            + write_1h * price.get("cache_write_1h", rate_write)) / 1_000_000


def run_cost(usage: dict, model_id: str, prices: dict) -> float | None:
    """Dollars for one run's `usage` on `model_id`, or None when the Price List has no price for the model
    (never $0 for a model it can't price)."""
    name = match(model_id or "", prices) if model_id else None
    price = prices.get(name) if name else None
    return round(cost(usage, price), 6) if price else None


def _add(total: dict, usage: dict) -> None:
    for key in USAGE_KEYS:
        total[key] = total.get(key, 0) + (usage.get(key) or 0)


def last_days(today: str, days: int = DAYS) -> list[str]:
    day = datetime.date.fromisoformat(today)
    return [(day - datetime.timedelta(days=n)).isoformat() for n in range(days - 1, -1, -1)]


def summarize(records: list[dict], prices: dict, month_usage: dict, model_id: str, today: str) -> dict:
    """A project's spend: `records` are its tokens per day and model (store.get_model_usage) from the first
    of the month or `DAYS` days back, whichever is earlier; `month_usage` its total for the month (store.get_usage).
    Tokens in the month's total that no daily record has (runs from before they were kept by model) are
    taken as the project's `model_id`'s. Returns the month's `total` in dollars, the spend of each of the
    last `DAYS` days, and each model used this month with its tokens and cost. A model the Price List has
    no price for is listed as `priced: False` and counts for nothing in the totals."""
    month = month_usage.get("month") or today[:7]
    by_model: dict[str, dict] = {}
    days = {day: 0.0 for day in last_days(today)}
    unpriced: set[str] = set()

    def priced(mid: str) -> dict | None:
        name = match(mid, prices)
        if not name:
            unpriced.add(mid)
        return prices.get(name) if name else None

    counted: dict = {}
    for record in records:
        price = priced(record["model_id"])
        if record["day"] in days and price:
            days[record["day"]] += cost(record, price)
        if record["day"].startswith(month):
            _add(by_model.setdefault(record["model_id"], {}), record)
            _add(counted, record)
    older = {key: max(0, (month_usage.get(key) or 0) - counted.get(key, 0)) for key in USAGE_KEYS}
    if model_id and (older["input_tokens"] or older["output_tokens"]):
        _add(by_model.setdefault(model_id, {}), older)
    models = []
    for mid, usage in by_model.items():
        price, name = priced(mid), match(mid, prices)
        models.append({"model_id": mid, "name": name or "", "priced": price is not None,
                       "cost": round(cost(usage, price), 6) if price else 0.0, **usage})
    models.sort(key=lambda m: (-m["cost"], m["model_id"]))
    # Nothing priced: no dollar figure at all, not $0 (the view falls back to the project's own prices).
    # Some models priced: the total is theirs alone, and `partial` says it leaves the others out.
    total = round(sum(m["cost"] for m in models), 6) if any(m["priced"] for m in models) else None
    return {"month": month, "currency": "USD", "total": total, "partial": total is not None and not all(m["priced"] for m in models),
            "days": [{"day": day, "cost": round(usd, 6)} for day, usd in days.items()],
            "models": models, "unpriced": sorted(unpriced), "error": ""}


# ---- keeping prices --------------------------------------------------------

class PriceCache:
    """Prices by region, read from the Price List when first asked for and again after CACHE_SECONDS.
    The read runs on a thread of its own, without the lock held, so a view never waits on the Price List:
    until the first read is done there are no prices, and while a later one runs, the ones read before
    are used. When it can't be read, the error is kept for RETRY_SECONDS before it is tried again.
    `background=False` reads in the calling thread instead (still without the lock; for tests)."""

    def __init__(self, fetch=None, background: bool = True):
        self.fetch = fetch or (lambda region: fetch_prices(region))
        self.background = background
        self.lock = threading.Lock()
        self.found: dict[str, tuple[float, dict]] = {}
        self.failed: dict[str, tuple[float, str]] = {}
        self.reading: set[str] = set()

    def _read(self, region: str) -> None:
        try:
            prices, error = self.fetch(region), ""
        except Exception as exc:  # noqa: BLE001 - the Price List is a nicety; the view still shows tokens
            prices, error = None, f"The AWS Price List couldn't be read: {exc}"[:300]
        with self.lock:
            self.reading.discard(region)
            if error:
                self.failed[region] = (time.time(), error)
            else:
                self.found[region] = (time.time(), prices)
                self.failed.pop(region, None)

    def get(self, region: str) -> dict:
        """{model name: {token type: dollars per million tokens}}. Raises RuntimeError when there are none
        yet: the Price List couldn't be read, or is still being read."""
        with self.lock:
            now = time.time()
            at, prices = self.found.get(region, (0, None))
            if prices is not None and now - at < CACHE_SECONDS:
                return prices
            failed_at, error = self.failed.get(region, (0, ""))
            start = region not in self.reading and not (error and now - failed_at < RETRY_SECONDS)
            if start:
                self.reading.add(region)
        if start:
            if self.background:
                threading.Thread(target=self._read, args=(region,), daemon=True, name="price-list").start()
            else:
                self._read(region)
        with self.lock:
            at, prices = self.found.get(region, (0, None))
            if prices is not None:
                return prices
            if region in self.reading:
                raise RuntimeError("Prices are still being read from the AWS Price List.")
            raise RuntimeError(self.failed.get(region, (0, "The AWS Price List couldn't be read."))[1])


PRICES = PriceCache()
