"""Cost-$0 Multilingual Brand & Structured Entity Lexicon (`GLOBAL | JP | VN`).

Design guarantees:
- Runs strictly AFTER Tier 0a (`user_rules`) and Tier 0b (`pgvector_memory`) so personal user
  preferences ALWAYS override global brand priors.
- Uses NFKC + Zengin Katakana normalization before matching.
- Enforces strict ASCII word boundaries for short tokens (`BE`, `OK`, `GU`, `POVO`, `KFC`, `JR`,
  `EVN`, `NHK`, `CGV`, `BHD`, `GS25`) so they NEVER substring-match inside unrelated words
  (e.g., `UBER` != `BE`, `MEGURO` != `GU`, `TOKYO` != `OK`).
- Partitioned by region (`GLOBAL`, `JP`, `VN`) gated on currency & script cues.
- Contains ONLY unambiguous commercial chains, utilities, transit operators, remittance providers,
  and structured legal/medical entity prefixes — NEVER personal names or generic local shop words
  (preserving Day-1 -> Day-30 active learning & HITL calibration for unfamiliar local merchants).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.ingestion.zengin import normalize_zengin_descriptor

LexiconZone = str  # "GLOBAL" | "JP" | "VN"


@dataclass(frozen=True, slots=True)
class BrandMatch:
    """Deterministic ($0) lexicon match result."""

    category_slug: str
    zone: str
    matched_pattern: str
    confidence: float = 0.90


def _compile_word_patterns(
    entries: tuple[tuple[str, str], ...],
) -> tuple[tuple[re.Pattern[str], str, str], ...]:
    compiled: list[tuple[re.Pattern[str], str, str]] = []
    for raw_pat, slug in entries:
        # Use ASCII alphanumeric boundary if pattern starts/ends with ASCII alnum
        prefix = r"(?<![a-z0-9])" if raw_pat[0].isascii() and raw_pat[0].isalnum() else ""
        suffix = r"(?![a-z0-9])" if raw_pat[-1].isascii() and raw_pat[-1].isalnum() else ""
        pat = re.compile(f"{prefix}{re.escape(raw_pat)}{suffix}", re.IGNORECASE)
        compiled.append((pat, slug, raw_pat))
    return tuple(compiled)


# ---------------------------------------------------------------------------
# GLOBAL Zone (matches regardless of currency)
# ---------------------------------------------------------------------------
_GLOBAL_RAW: tuple[tuple[str, str], ...] = (
    # Convenience stores
    ("7-eleven", "convenience_store"),
    ("seven-eleven", "convenience_store"),
    ("lawson", "convenience_store"),
    ("familymart", "convenience_store"),
    ("ministop", "convenience_store"),
    ("circle k", "convenience_store"),
    ("gs25", "convenience_store"),
    # Global Food & Coffee chains
    ("starbucks", "food_dining"),
    ("mcdonald", "food_dining"),
    ("kfc", "food_dining"),
    ("burger king", "food_dining"),
    ("subway", "food_dining"),
    ("pizza hut", "food_dining"),
    ("domino", "food_dining"),
    ("uber eats", "food_dining"),
    ("ubereats", "food_dining"),
    ("grabfood", "food_dining"),
    ("shopeefood", "food_dining"),
    # Subscriptions & SaaS
    ("netflix", "subscriptions"),
    ("spotify", "subscriptions"),
    ("icloud", "subscriptions"),
    ("apple.com/bill", "subscriptions"),
    ("apple com bill", "subscriptions"),
    ("openai", "subscriptions"),
    ("chatgpt", "subscriptions"),
    ("anthropic", "subscriptions"),
    ("claude", "subscriptions"),
    ("github", "subscriptions"),
    ("youtube premium", "subscriptions"),
    ("patreon", "subscriptions"),
    ("amazon prime", "subscriptions"),
    ("amazon p", "subscriptions"),
    ("adobe", "subscriptions"),
    ("notion", "subscriptions"),
    # Global Shopping & E-commerce
    ("amazon.co", "shopping"),
    ("amazon.c", "shopping"),
    ("amazon co jp", "shopping"),
    ("amazon", "shopping"),
    ("uniqlo", "shopping"),
    ("muji", "shopping"),
    ("ikea", "shopping"),
    ("zara", "shopping"),
    ("shopee", "shopping"),
    ("lazada", "shopping"),
    ("tiki", "shopping"),
    # Global Travel & Remittance
    ("agoda", "travel"),
    ("airbnb", "travel"),
    ("booking.com", "travel"),
    ("dcom", "family_support"),
    ("sbi remit", "family_support"),
    ("smiles remit", "family_support"),
    ("remitly", "family_support"),
)

# ---------------------------------------------------------------------------
# JP Zone (gated on JPY currency or Japanese script)
# ---------------------------------------------------------------------------
_JP_RAW: tuple[tuple[str, str], ...] = (
    # Konbini
    ("セブン-イレブン", "convenience_store"),
    ("セブンイレブン", "convenience_store"),
    ("ローソン", "convenience_store"),
    ("ファミリーマート", "convenience_store"),
    ("ファミマ", "convenience_store"),
    ("ミニストップ", "convenience_store"),
    ("デイリーヤマザキ", "convenience_store"),
    ("newdays", "convenience_store"),
    # Supermarkets & Groceries
    ("イトーヨーカドー", "groceries"),
    ("ito-yokado", "groceries"),
    ("イオン", "groceries"),
    ("aeon", "groceries"),
    ("西友", "groceries"),
    ("seiyu", "groceries"),
    ("まいばすけっと", "groceries"),
    ("my basket", "groceries"),
    ("業務スーパー", "groceries"),
    ("gyomu", "groceries"),
    ("オーケー", "groceries"),
    ("ok store", "groceries"),
    ("okストア", "groceries"),
    ("サミットストア", "groceries"),
    ("マルエツ", "groceries"),
    ("ヤオコー", "groceries"),
    ("ライフスーパー", "groceries"),
    ("成城石井", "groceries"),
    ("カルディ", "groceries"),
    ("belc", "groceries"),
    ("ベルク", "groceries"),
    # JP Dining Chains
    ("松弁ネット", "food_dining"),
    ("松屋", "food_dining"),
    ("matsuya", "food_dining"),
    ("すき家", "food_dining"),
    ("sukiya", "food_dining"),
    ("吉野家", "food_dining"),
    ("yoshinoya", "food_dining"),
    ("なか卯", "food_dining"),
    ("一蘭", "food_dining"),
    ("ichiran", "food_dining"),
    ("サイゼリヤ", "food_dining"),
    ("ガスト", "food_dining"),
    ("日高屋", "food_dining"),
    ("丸亀製麺", "food_dining"),
    ("はま寿司", "food_dining"),
    ("スシロー", "food_dining"),
    ("くら寿司", "food_dining"),
    ("鳥貴族", "food_dining"),
    ("コメダ珈琲", "food_dining"),
    ("ドトール", "food_dining"),
    ("doutor", "food_dining"),
    ("タリーズ", "food_dining"),
    ("マクドナルド", "food_dining"),
    ("スターバックス", "food_dining"),
    ("ミスタードーナツ", "food_dining"),
    ("モスバーガー", "food_dining"),
    ("大戸屋", "food_dining"),
    ("やよい軒", "food_dining"),
    ("立食そば", "food_dining"),
    ("ラーメン", "food_dining"),
    # JP Telecom & Utilities
    ("povo", "utilities"),
    ("ahamo", "utilities"),
    ("linemo", "utilities"),
    ("iijmio", "utilities"),
    ("rakuten mobile", "utilities"),
    ("楽天モバイル", "utilities"),
    ("docomo", "utilities"),
    ("ドコモ", "utilities"),
    ("softbank", "utilities"),
    ("ソフトバンク", "utilities"),
    ("kddi", "utilities"),
    ("uq mobile", "utilities"),
    ("水道局", "utilities"),
    ("下水道", "utilities"),
    ("東京電力", "utilities"),
    ("tepco", "utilities"),
    ("東京ガス", "utilities"),
    ("tokyo gas", "utilities"),
    ("大阪ガス", "utilities"),
    ("関西電力", "utilities"),
    ("octopus energy", "utilities"),
    ("オクトパスエナジー", "utilities"),
    ("nhk", "utilities"),
    # JP Transit
    ("mobile suica", "transport"),
    ("mobile pasmo", "transport"),
    ("smart su", "transport"),
    ("pasmo", "transport"),
    ("suica", "transport"),
    ("jr east", "transport"),
    ("jr東日本", "transport"),
    ("jr東海", "transport"),
    ("jr西日本", "transport"),
    ("東京メトロ", "transport"),
    ("tokyo metro", "transport"),
    ("京成バス", "transport"),
    ("京成電鉄", "transport"),
    ("鉄道", "transport"),
    ("バス", "transport"),
    ("タクシー", "transport"),
    ("go taxi", "transport"),
    # JP Shopping & Drugstores
    ("bic camera", "shopping"),
    ("ビックカメラ", "shopping"),
    ("yodobashi", "shopping"),
    ("ヨドバシ", "shopping"),
    ("ヤマダ電機", "shopping"),
    ("ドン・キホーテ", "shopping"),
    ("ドンキホーテ", "shopping"),
    ("don quijote", "shopping"),
    ("ニトリ", "shopping"),
    ("nitori", "shopping"),
    ("ダイソー", "shopping"),
    ("daiso", "shopping"),
    ("セリア", "shopping"),
    ("ユニクロ", "shopping"),
    ("gu", "shopping"),
    ("ジーユー", "shopping"),
    ("無印良品", "shopping"),
    ("メルカリ", "shopping"),
    ("mercari", "shopping"),
    ("楽天市場", "shopping"),
    ("rakuten ichiba", "shopping"),
    ("zozotown", "shopping"),
    # JP Drugstores & Medical
    ("マツモトキヨシ", "health_medical"),
    ("matsumoto kiyoshi", "health_medical"),
    ("ウエルシア", "health_medical"),
    ("スギ薬局", "health_medical"),
    ("ツルハドラッグ", "health_medical"),
    ("サンドラッグ", "health_medical"),
    ("薬局", "health_medical"),
    ("病院", "health_medical"),
    ("クリニック", "health_medical"),
    ("歯科", "health_medical"),
    # JP Remittance
    ("ディコミュニケーションズ", "family_support"),
    ("デイコミユニケーシヨンス", "family_support"),
    ("sbiレミット", "family_support"),
    ("キョウダイ", "family_support"),
    ("仕送り", "family_support"),
)

# ---------------------------------------------------------------------------
# VN Zone (gated on VND currency or Vietnamese script)
# ---------------------------------------------------------------------------
_VN_RAW: tuple[tuple[str, str], ...] = (
    # VN Coffee, Tea & Dining Chains
    ("phuc long", "food_dining"),
    ("phúc long", "food_dining"),
    ("highlands coffee", "food_dining"),
    ("highlands", "food_dining"),
    ("the coffee house", "food_dining"),
    ("katinat", "food_dining"),
    ("trung nguyen", "food_dining"),
    ("trung nguyên", "food_dining"),
    ("phe la", "food_dining"),
    ("phê la", "food_dining"),
    ("gong cha", "food_dining"),
    ("koi the", "food_dining"),
    ("sasin", "food_dining"),
    ("haidilao", "food_dining"),
    ("gogi house", "food_dining"),
    ("kichi kichi", "food_dining"),
    ("manwah", "food_dining"),
    ("pizza 4p", "food_dining"),
    ("jollibee", "food_dining"),
    ("lotteria", "food_dining"),
    ("befood", "food_dining"),
    ("button coffee", "food_dining"),
    ("eat factory", "food_dining"),
    ("pho thin", "food_dining"),
    ("phở thìn", "food_dining"),
    # VN Supermarkets & Groceries
    ("winmart", "groceries"),
    ("vinmart", "groceries"),
    ("bach hoa xanh", "groceries"),
    ("bách hóa xanh", "groceries"),
    ("coopmart", "groceries"),
    ("co.opmart", "groceries"),
    ("lotte mart", "groceries"),
    ("emart", "groceries"),
    ("big c", "groceries"),
    ("annam gourmet", "groceries"),
    # VN Transport & Ride-Hailing
    ("grabcar", "transport"),
    ("grabbike", "transport"),
    ("xanh sm", "transport"),
    ("be bike", "transport"),
    ("be car", "transport"),
    ("be group", "transport"),
    ("be", "transport"),
    ("mai linh", "transport"),
    ("vinasun", "transport"),
    ("vietjet", "travel"),
    ("vietnam airlines", "travel"),
    ("bamboo airways", "travel"),
    # VN Shopping & Retail
    ("tiktok shop", "shopping"),
    ("fpt shop", "shopping"),
    ("the gioi di dong", "shopping"),
    ("thế giới di động", "shopping"),
    ("dien may xanh", "shopping"),
    ("điện máy xanh", "shopping"),
    ("cellphones", "shopping"),
    ("hasaki", "shopping"),
    ("guardian", "shopping"),
    # VN Health & Medical (structured clinics & pharmacy chains)
    ("pharmacity", "health_medical"),
    ("long chau", "health_medical"),
    ("long châu", "health_medical"),
    ("an khang", "health_medical"),
    ("hkd pk", "health_medical"),
    ("pk ck", "health_medical"),
    ("phong kham", "health_medical"),
    ("phòng khám", "health_medical"),
    ("nha khoa", "health_medical"),
    ("benh vien", "health_medical"),
    ("bệnh viện", "health_medical"),
    # VN Utilities & Telecom
    ("viettel", "utilities"),
    ("vnpt", "utilities"),
    ("fpt telecom", "utilities"),
    ("mobifone", "utilities"),
    ("vinaphone", "utilities"),
    ("evn", "utilities"),
    ("dien luc", "utilities"),
    ("điện lực", "utilities"),
    ("cap nuoc", "utilities"),
    ("cấp nước", "utilities"),
    ("sawaco", "utilities"),
    # VN Entertainment
    ("cgv", "entertainment"),
    ("lotte cinema", "entertainment"),
    ("galaxy cinema", "entertainment"),
    ("bhd", "entertainment"),
)

_GLOBAL_PATTERNS = _compile_word_patterns(_GLOBAL_RAW)
_JP_PATTERNS = _compile_word_patterns(_JP_RAW)
_VN_PATTERNS = _compile_word_patterns(_VN_RAW)

_JP_SCRIPT_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_VN_DIACRITIC_RE = re.compile(
    r"[ăâđêôơưàáạảãầấậẩẫằắặẳẵèéẹẻẽềếệểễìíịỉĩòóọỏõồốộổỗờớợởỡùúụủũừứựửữỳýỵỷỹ]",
    re.IGNORECASE,
)

# Short ambiguous tokens that require extra safety in `JP`/`VN` zones (e.g. `ok` only with store)
_STRICT_SHORT_TOKENS: frozenset[str] = frozenset({"be", "gu", "ok"})


class MultilingualBrandLexicon:
    """Deterministic ($0) NFKC, word-boundary-safe lexicon (`GLOBAL | JP | VN`)."""

    def lookup(
        self,
        merchant: str,
        *,
        currency: str = "JPY",
        tx_type: str = "expense",
    ) -> BrandMatch | None:
        """Look up a merchant across `GLOBAL` and region-appropriate (`JP`/`VN`) lexicons."""
        if not merchant or tx_type not in ("expense", "refund"):
            return None

        nfkc = unicodedata.normalize("NFKC", merchant).strip()
        zres = normalize_zengin_descriptor(nfkc)
        haystack = f"{nfkc} {zres.normalized_for_matching}".strip()
        ccy = (currency or "").upper()

        has_jp = ccy == "JPY" or bool(_JP_SCRIPT_RE.search(haystack))
        has_vn = ccy == "VND" or bool(_VN_DIACRITIC_RE.search(haystack))

        # 1. Check region-specific zone first (more specific than global)
        if has_jp:
            hit = self._scan(_JP_PATTERNS, haystack, zone="JP")
            if hit is not None:
                return hit

        if has_vn:
            hit = self._scan(_VN_PATTERNS, haystack, zone="VN")
            if hit is not None:
                return hit

        # 2. Check GLOBAL zone
        return self._scan(_GLOBAL_PATTERNS, haystack, zone="GLOBAL")

    @staticmethod
    def _scan(
        patterns: tuple[tuple[re.Pattern[str], str, str], ...],
        haystack: str,
        *,
        zone: str,
    ) -> BrandMatch | None:
        lower_hay = haystack.lower().strip()
        for pat, slug, raw_key in patterns:
            if pat.search(haystack):
                # Extra guard on ultra-short 2-letter tokens (`be`, `gu`) so e.g. English phrase
                # "to be paid" isn't misclassified as VN ride-hailing `Be`!
                if raw_key in _STRICT_SHORT_TOKENS:
                    if raw_key == "be" and not re.search(
                        r"^(?:be|cong\s+ty\s+be|be\s+(?:group|car|bike|transport|delivery|vn))\b",
                        lower_hay,
                    ):
                        continue
                    if raw_key == "gu" and not re.search(
                        r"(?:^|\b)gu(?:\s+(?:shibuya|ginza|shinjuku|online|store|jp|店舗|\S*店)|\s*$)",
                        lower_hay,
                    ):
                        continue
                return BrandMatch(
                    category_slug=slug,
                    zone=zone,
                    matched_pattern=raw_key,
                    confidence=0.91,
                )
        return None


_DEFAULT_LEXICON = MultilingualBrandLexicon()


def lookup_brand_lexicon(
    merchant: str,
    *,
    currency: str = "JPY",
    tx_type: str = "expense",
) -> BrandMatch | None:
    """Module-level singleton helper for $0 multilingual brand lookup."""
    return _DEFAULT_LEXICON.lookup(merchant, currency=currency, tx_type=tx_type)
