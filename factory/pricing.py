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
# Prices that aren't the plain on-demand price per token of a text model. Long-context requests are
# priced apart, under usage types like "USE1_input_tokens_long_ctx_standard" or "...-long-context-...".
_SKIP = re.compile(r"batch|provisioned|reserved|commitment|flex|priority|latency|long[-_ ]?(context|ctx)|lctx|custom|"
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


def _entries(products: list) -> dict[tuple[str, str], list[tuple[float, str]]]:
    """{(model name, token type): [(dollars per million tokens, usage type), ...]} for the Price List products
    that are on-demand token prices; a cross-region (global) price is under "<name> (global)"."""
    entries: dict[tuple[str, str], list[tuple[float, str]]] = {}
    for product in products:
        found = parse_product(product)
        if not found:
            continue
        name, kind, usd, usage_type = found
        if "global" in usage_type.lower():
            name = f"{name} (global)"
        entries.setdefault((name, kind), []).append((usd, usage_type))
    return entries


def _base(entries: list[tuple[float, str]]) -> tuple[float, str]:
    """The base price of entries competing for one model and token type, whatever order they came in: the
    usage type with the fewest words (the fewest markers added to the plain one), then the lowest price."""
    return min(entries, key=lambda e: (len(re.findall(r"[a-z]+|\d+", e[1].lower())), e[0], e[1]))


def build_prices(products: list) -> dict[str, dict]:
    """Price List products as {model name: {token type: dollars per million tokens}}. The regional price is
    kept apart from a cross-region (global) one, which is under "<name> (global)". Variants that aren't the
    base on-demand price (batch, flex, priority, long context, ...) are skipped (_SKIP); where entries still
    compete for a model and token type, the base one is kept (_base), so the order they come in doesn't matter."""
    prices: dict[str, dict] = {}
    for (name, kind), found in _entries(products).items():
        prices.setdefault(name, {})[kind] = _base(found)[0]
    return {name: kinds for name, kinds in prices.items() if "input" in kinds or "output" in kinds}


def competing(products: list) -> dict[tuple[str, str], list[tuple[float, str]]]:
    """The (model name, token type) pairs that more than one Price List entry maps to, with those entries:
    for checking which models' prices build_prices had to choose between."""
    return {key: sorted(found) for key, found in _entries(products).items() if len(found) > 1}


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


# ---- reading model names from Bedrock ---------------------------------------

def _model_id(arn_or_id: str) -> str:
    """The id at the end of a model or inference profile ARN ("…:foundation-model/anthropic.claude-…"), or the id itself."""
    return (arn_or_id or "").rsplit("/", 1)[-1]


def build_names(foundation: list[dict], profiles: list[dict]) -> dict[str, str]:
    """{model id or inference profile id: the model's name}, from Bedrock's foundation model summaries
    (`modelId`, `modelName`) and inference profile summaries (`inferenceProfileId` and the `models` it
    calls): a profile takes the name of the foundation model it points to."""
    names = {m["modelId"]: m["modelName"] for m in foundation if m.get("modelId") and m.get("modelName")}
    for p in profiles:
        profile_id = p.get("inferenceProfileId")
        if not profile_id:
            continue
        for target in p.get("models") or []:
            name = names.get(_model_id(target.get("modelArn") or ""))
            if name:
                names[profile_id] = name
                break
    return names


def fetch_names(region: str, client=None) -> dict[str, str]:
    """Bedrock's model names in `region`, read with ListFoundationModels and ListInferenceProfiles (see build_names)."""
    client = client or boto3.client("bedrock", region_name=region, config=CLIENT_LIMITS)
    foundation = client.list_foundation_models().get("modelSummaries") or []
    profiles, token = [], None
    while True:
        page = client.list_inference_profiles(maxResults=1000, **({"nextToken": token} if token else {}))
        profiles += page.get("inferenceProfileSummaries") or []
        token = page.get("nextToken")
        if not token:
            break
    return build_names(foundation, profiles)


def bedrock_name(model_id: str, names: dict) -> str | None:
    """The name Bedrock gives the model `model_id` (an id, a profile id or an ARN of either), or None.
    A cross-region profile Bedrock didn't list is looked up by the model id after its prefix."""
    mid = _model_id(model_id)
    if names.get(mid):
        return names[mid]
    scope, _, base = mid.partition(".")
    if base and scope in _REGIONAL_PREFIXES:
        return names.get(base) or None
    return None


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


def _provider(model_id: str) -> str:
    """The provider part of a Bedrock model id ("openai" in "us.openai.gpt-6.2-sol"), or ""."""
    segments = _model_id(model_id).split(".")
    if len(segments) > 2 and segments[0] in _REGIONAL_PREFIXES:
        segments = segments[1:]
    return segments[0].lower() if len(segments) > 1 else ""


def _word_match(model_id: str, prices: dict) -> str | None:
    """The regional Price List name in `prices` that has the words of `model_id`: every word of the name
    must be in the id, except words that only name the provider ("OpenAI", or the id's own provider), and
    the version numbers must be the same; of those, the one with the most words in common."""
    wanted = model_words(model_id)
    if not wanted:
        return None
    provider = set(_words(_provider(model_id)))
    numbers = {w for w in wanted if not w.isalpha()}
    best, score = None, (0, 0)
    for name in prices:
        if name.endswith(" (global)"):
            continue
        words = [w for w in _words(name) if w not in _NOT_NAME and w not in provider]
        if {w for w in words if not w.isalpha()} != numbers or not set(words) <= set(wanted):
            continue
        common = len(set(words) & set(wanted))
        if common and (common, -len(words)) > score:
            best, score = name, (common, -len(words))
    return best


def match(model_id: str, prices: dict, names: dict | None = None, manual: dict | None = None) -> str | None:
    """The Price List name in `prices` that is the model `model_id` names, or None. First the name `manual`
    gives the id ({model id: Price List name}, set by hand), then the name Bedrock gives the model (`names`,
    see fetch_names) where the Price List has exactly that name, and else the words of the two (_word_match).
    A "global." model id takes the cross-region price where the Price List has one."""
    mid = _model_id(model_id)
    by_hand = (manual or {}).get(model_id) or (manual or {}).get(mid)
    if by_hand and by_hand in prices:
        if by_hand.endswith(" (global)"):
            return by_hand
        best = by_hand
    else:
        exact = bedrock_name(model_id, names or {})
        best = exact if exact and exact in prices and not exact.endswith(" (global)") else _word_match(model_id, prices)
    if best and mid.startswith("global.") and f"{best} (global)" in prices:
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


EARLIER = "Earlier runs (model not recorded)"


def summarize(records: list[dict], prices: dict, month_usage: dict, model_id: str, today: str,
              names: dict | None = None, manual: dict | None = None, assumed: bool = False) -> dict:
    """A project's spend: `records` are its tokens per day and model (store.get_model_usage) from the first
    of the month or `DAYS` days back, whichever is earlier; `month_usage` its total for the month (store.get_usage).
    Tokens in the month's total that no daily record has (runs from before they were kept by model) are
    listed on a line of their own (`earlier: True`, labelled EARLIER), priced at `model_id`: the model in
    effect when they ran, or, with `assumed`, the one taken to have run them as it can't be known. Returns the month's `total` in dollars, the spend of each of the
    last `DAYS` days, and each model used this month with its tokens and cost. A model the Price List has
    no price for is listed as `priced: False` and counts for nothing in the totals. `names` and `manual` are
    match's: Bedrock's model names and the Price List names set by hand."""
    month = month_usage.get("month") or today[:7]
    by_model: dict[str, dict] = {}
    days = {day: 0.0 for day in last_days(today)}
    unpriced: set[str] = set()

    def priced(mid: str) -> dict | None:
        name = match(mid, prices, names, manual)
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
    models = []

    def line(mid: str, usage: dict, **extra) -> dict:
        price, name = priced(mid), match(mid, prices, names, manual)
        return {"model_id": mid, "name": name or "", "priced": price is not None,
                "cost": round(cost(usage, price), 6) if price else 0.0, **usage, **extra}

    for mid, usage in by_model.items():
        models.append(line(mid, usage))
    if model_id and (older["input_tokens"] or older["output_tokens"]):
        models.append(line(model_id, older, earlier=True, assumed=assumed, label=EARLIER))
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
    `background=False` reads in the calling thread instead (still without the lock; for tests).
    `source` is what is read, as the errors name it; NAMES keeps Bedrock's model names the same way."""

    def __init__(self, fetch=None, background: bool = True, source: str = "the AWS Price List"):
        self.fetch = fetch or (lambda region: fetch_prices(region))
        self.background = background
        self.source = source
        self.lock = threading.Lock()
        self.found: dict[str, tuple[float, dict]] = {}
        self.failed: dict[str, tuple[float, str]] = {}
        self.reading: set[str] = set()

    def _read(self, region: str) -> None:
        try:
            prices, error = self.fetch(region), ""
        except Exception as exc:  # noqa: BLE001 - the Price List is a nicety; the view still shows tokens
            prices, error = None, f"{self.source[:1].upper()}{self.source[1:]} couldn't be read: {exc}"[:300]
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
                raise RuntimeError(f"Prices are still being read from {self.source}.")
            raise RuntimeError(self.failed.get(region, (0, f"{self.source[:1].upper()}{self.source[1:]} couldn't be read."))[1])


def names_or_none(region: str) -> dict:
    """Bedrock's model names for `region` (NAMES), or {} while they are being read or when Bedrock can't be
    read: pricing then falls back to matching words, and the dollar figure is still shown."""
    try:
        return NAMES.get(region)
    except Exception:  # noqa: BLE001 - the names only make matching exact; words still match without them
        return {}


PRICES = PriceCache()
NAMES = PriceCache(fetch=lambda region: fetch_names(region), source="Bedrock's model list")
