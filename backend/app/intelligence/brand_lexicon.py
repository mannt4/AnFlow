"""Cost-$0 Multilingual Brand & Structured Entity Lexicon (`GLOBAL | JP | VN`).

Design guarantees:
- Runs strictly AFTER Tier 0a (`user_rules` / `user_taught` entity memory) and Tier 0b
  (`pgvector_memory`) so personal user preferences ALWAYS override global brand priors.
- Uses NFKC + Zengin Katakana normalization before matching.
- Enforces strict ASCII word boundaries for short tokens (`BE`, `OK`, `GU`, `POVO`, `KFC`, `JR`,
  `EVN`, `NHK`, `CGV`, `BHD`, `GS25`) so they NEVER substring-match inside unrelated words.
- Enforces specificity & negative-trap guards (e.g. `松屋銀座` -> `Matsuya Ginza` shopping,
  NEVER `Matsuya` dining; `イオンカード` / `AEON Card` -> `AEON Card` transfer/card,
  NEVER `AEON` groceries).
- Supports BOTH:
  1. `lookup_brand_lexicon(...)` for `$0` category + canonical_brand classification
     (`expense`/`refund`).
  2. `lookup_canonical_brand(...)` & `expand_brand_aliases(...)` across ALL `tx_type`s
     (including `transfer`/`ewallet_topup`/`card_repayment`) for Copilot v2 cross-lingual retrieval.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

from app.ingestion.zengin import normalize_zengin_descriptor

LexiconZone = str  # "GLOBAL" | "JP" | "VN"


@dataclass(frozen=True, slots=True)
class BrandMatch:
    """Deterministic ($0) lexicon match result including canonical brand entity."""

    category_slug: str
    zone: str
    matched_pattern: str
    confidence: float = 0.90
    canonical_brand: str | None = None
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CanonicalBrandHit:
    """Canonical entity resolution result across all transaction types (incl. transfers)."""

    canonical_brand: str
    matched_pattern: str
    aliases: tuple[str, ...]
    category_slug: str | None = None
    zone: str = "GLOBAL"


def _compile_word_patterns(
    entries: tuple[tuple[str, str, str], ...],
) -> tuple[tuple[re.Pattern[str], str, str, str], ...]:
    compiled: list[tuple[re.Pattern[str], str, str, str]] = []
    for raw_pat, slug, brand in entries:
        prefix = r"(?<![a-z0-9])" if raw_pat[0].isascii() and raw_pat[0].isalnum() else ""
        suffix = r"(?![a-z0-9])" if raw_pat[-1].isascii() and raw_pat[-1].isalnum() else ""
        pat = re.compile(f"{prefix}{re.escape(raw_pat)}{suffix}", re.IGNORECASE)
        compiled.append((pat, slug, raw_pat, brand))
    return tuple(compiled)


# ---------------------------------------------------------------------------
# GLOBAL Zone: (pattern, category_slug, canonical_brand)
# ---------------------------------------------------------------------------
_GLOBAL_RAW: tuple[tuple[str, str, str], ...] = (
    # Convenience stores
    ("7-eleven", "convenience_store", "7-Eleven"),
    ("seven-eleven", "convenience_store", "7-Eleven"),
    ("lawson", "convenience_store", "Lawson"),
    ("familymart", "convenience_store", "FamilyMart"),
    ("ministop", "convenience_store", "Ministop"),
    ("circle k", "convenience_store", "Circle K"),
    ("gs25", "convenience_store", "GS25"),
    # Global Food & Coffee chains
    ("starbucks", "food_dining", "Starbucks"),
    ("mcdonald", "food_dining", "McDonald's"),
    ("kfc", "food_dining", "KFC"),
    ("burger king", "food_dining", "Burger King"),
    ("subway", "food_dining", "Subway"),
    ("pizza hut", "food_dining", "Pizza Hut"),
    ("domino", "food_dining", "Domino's"),
    ("uber eats", "food_dining", "Uber Eats"),
    ("ubereats", "food_dining", "Uber Eats"),
    ("grabfood", "food_dining", "GrabFood"),
    ("shopeefood", "food_dining", "ShopeeFood"),
    # Subscriptions & SaaS
    ("netflix", "subscriptions", "Netflix"),
    ("spotify", "subscriptions", "Spotify"),
    ("icloud", "subscriptions", "Apple iCloud"),
    ("apple.com/bill", "subscriptions", "Apple Services"),
    ("apple com bill", "subscriptions", "Apple Services"),
    ("openai", "subscriptions", "OpenAI"),
    ("chatgpt", "subscriptions", "OpenAI"),
    ("anthropic", "subscriptions", "Anthropic"),
    ("claude", "subscriptions", "Anthropic"),
    ("github", "subscriptions", "GitHub"),
    ("youtube premium", "subscriptions", "YouTube Premium"),
    ("patreon", "subscriptions", "Patreon"),
    ("amazon prime", "subscriptions", "Amazon Prime"),
    ("amazon p", "subscriptions", "Amazon Prime"),
    ("adobe", "subscriptions", "Adobe"),
    ("notion", "subscriptions", "Notion"),
    # Global Shopping & E-commerce
    ("amazon.co", "shopping", "Amazon"),
    ("amazon.c", "shopping", "Amazon"),
    ("amazon co jp", "shopping", "Amazon"),
    ("amazon", "shopping", "Amazon"),
    ("uniqlo", "shopping", "Uniqlo"),
    ("muji", "shopping", "MUJI"),
    ("ikea", "shopping", "IKEA"),
    ("zara", "shopping", "ZARA"),
    ("shopee", "shopping", "Shopee"),
    ("lazada", "shopping", "Lazada"),
    ("tiki", "shopping", "Tiki"),
    # Global Travel & Remittance
    ("agoda", "travel", "Agoda"),
    ("airbnb", "travel", "Airbnb"),
    ("booking.com", "travel", "Booking.com"),
    ("dcom", "family_support", "DCOM"),
    ("sbi remit", "family_support", "SBI Remit"),
    ("smiles remit", "family_support", "Smiles Remit"),
    ("remitly", "family_support", "Remitly"),
)

# ---------------------------------------------------------------------------
# JP Zone: specific / disambiguating entries MUST come before shorter prefixes!
# ---------------------------------------------------------------------------
_JP_RAW: tuple[tuple[str, str, str], ...] = (
    # Specificity Guards (disambiguate department stores & sub-brands before shorter prefixes)
    ("松屋銀座", "shopping", "Matsuya Ginza"),
    ("松屋浅草", "shopping", "Matsuya Asakusa"),
    ("matsuya ginza", "shopping", "Matsuya Ginza"),
    ("matsuya asakusa", "shopping", "Matsuya Asakusa"),
    # Konbini
    ("セブン-イレブン", "convenience_store", "7-Eleven"),
    ("セブンイレブン", "convenience_store", "7-Eleven"),
    ("ローソン", "convenience_store", "Lawson"),
    ("ファミリーマート", "convenience_store", "FamilyMart"),
    ("ファミマ", "convenience_store", "FamilyMart"),
    ("ミニストップ", "convenience_store", "Ministop"),
    ("デイリーヤマザキ", "convenience_store", "Daily Yamazaki"),
    ("newdays", "convenience_store", "NewDays"),
    # Supermarkets & Groceries
    ("イトーヨーカドー", "groceries", "Ito-Yokado"),
    ("ito-yokado", "groceries", "Ito-Yokado"),
    ("イオン", "groceries", "AEON"),
    ("aeon", "groceries", "AEON"),
    ("西友", "groceries", "Seiyu"),
    ("seiyu", "groceries", "Seiyu"),
    ("まいばすけっと", "groceries", "My Basket"),
    ("my basket", "groceries", "My Basket"),
    ("業務スーパー", "groceries", "Gyomu Super"),
    ("gyomu super", "groceries", "Gyomu Super"),
    ("gyomu", "groceries", "Gyomu Super"),
    ("オーケー", "groceries", "OK Store"),
    ("ok store", "groceries", "OK Store"),
    ("okストア", "groceries", "OK Store"),
    ("サミットストア", "groceries", "Summit Store"),
    ("マルエツ", "groceries", "Maruetsu"),
    ("ヤオコー", "groceries", "Yaoko"),
    ("ライフスーパー", "groceries", "Life Supermarket"),
    ("成城石井", "groceries", "Seijo Ishii"),
    ("カルディ", "groceries", "Kaldi"),
    ("belc", "groceries", "Belc"),
    ("ベルク", "groceries", "Belc"),
    # JP Dining Chains
    ("松弁ネット", "food_dining", "Matsuya"),
    ("松屋フーズ", "food_dining", "Matsuya"),
    ("松屋", "food_dining", "Matsuya"),
    ("matsuya", "food_dining", "Matsuya"),
    ("すき家", "food_dining", "Sukiya"),
    ("sukiya", "food_dining", "Sukiya"),
    ("吉野家", "food_dining", "Yoshinoya"),
    ("yoshinoya", "food_dining", "Yoshinoya"),
    ("なか卯", "food_dining", "Nakau"),
    ("nakau", "food_dining", "Nakau"),
    ("一蘭", "food_dining", "Ichiran"),
    ("ichiran", "food_dining", "Ichiran"),
    ("サイゼリヤ", "food_dining", "Saizeriya"),
    ("saizeriya", "food_dining", "Saizeriya"),
    ("ガスト", "food_dining", "Gusto"),
    ("日高屋", "food_dining", "Hidakaya"),
    ("hidakaya", "food_dining", "Hidakaya"),
    ("丸亀製麺", "food_dining", "Marugame Seimen"),
    ("はま寿司", "food_dining", "Hama Sushi"),
    ("スシロー", "food_dining", "Sushiro"),
    ("くら寿司", "food_dining", "Kura Sushi"),
    ("鳥貴族", "food_dining", "Torikizoku"),
    ("コメダ珈琲", "food_dining", "Komeda's Coffee"),
    ("ドトール", "food_dining", "Doutor"),
    ("doutor", "food_dining", "Doutor"),
    ("タリーズ", "food_dining", "Tully's Coffee"),
    ("マクドナルド", "food_dining", "McDonald's"),
    ("スターバックス", "food_dining", "Starbucks"),
    ("ミスタードーナツ", "food_dining", "Mister Donut"),
    ("モスバーガー", "food_dining", "MOS Burger"),
    ("大戸屋", "food_dining", "Ootoya"),
    ("やよい軒", "food_dining", "Yayoiken"),
    ("立食そば", "food_dining", "Soba Shop"),
    ("ラーメン", "food_dining", "Ramen"),
    # JP Telecom & Utilities
    ("povo", "utilities", "povo"),
    ("ahamo", "utilities", "ahamo"),
    ("linemo", "utilities", "LINEMO"),
    ("iijmio", "utilities", "IIJmio"),
    ("rakuten mobile", "utilities", "Rakuten Mobile"),
    ("楽天モバイル", "utilities", "Rakuten Mobile"),
    ("docomo", "utilities", "NTT Docomo"),
    ("ドコモ", "utilities", "NTT Docomo"),
    ("softbank", "utilities", "SoftBank"),
    ("ソフトバンク", "utilities", "SoftBank"),
    ("kddi", "utilities", "KDDI / au"),
    ("uq mobile", "utilities", "UQ Mobile"),
    ("水道局", "utilities", "Water Utility"),
    ("下水道", "utilities", "Water Utility"),
    ("東京電力", "utilities", "TEPCO"),
    ("tepco", "utilities", "TEPCO"),
    ("東京ガス", "utilities", "Tokyo Gas"),
    ("tokyo gas", "utilities", "Tokyo Gas"),
    ("大阪ガス", "utilities", "Osaka Gas"),
    ("関西電力", "utilities", "Kansai Electric"),
    ("octopus energy", "utilities", "Octopus Energy"),
    ("オクトパスエナジー", "utilities", "Octopus Energy"),
    ("octopus", "utilities", "Octopus Energy"),
    ("nhk", "utilities", "NHK"),
    # JP Transit
    ("mobile suica", "transport", "Suica"),
    ("mobile pasmo", "transport", "PASMO"),
    ("smart su", "transport", "Suica"),
    ("pasmo", "transport", "PASMO"),
    ("suica", "transport", "Suica"),
    ("jr east", "transport", "JR East"),
    ("jr東日本", "transport", "JR East"),
    ("jr東海", "transport", "JR Central"),
    ("jr西日本", "transport", "JR West"),
    ("東京メトロ", "transport", "Tokyo Metro"),
    ("tokyo metro", "transport", "Tokyo Metro"),
    ("京成バス", "transport", "Keisei Bus"),
    ("京成電鉄", "transport", "Keisei Railway"),
    ("鉄道", "transport", "Railway"),
    ("バス", "transport", "Bus"),
    ("タクシー", "transport", "Taxi"),
    ("go taxi", "transport", "GO Taxi"),
    # JP Shopping & Drugstores
    ("bic camera", "shopping", "Bic Camera"),
    ("ビックカメラ", "shopping", "Bic Camera"),
    ("yodobashi", "shopping", "Yodobashi Camera"),
    ("ヨドバシ", "shopping", "Yodobashi Camera"),
    ("ヤマダ電機", "shopping", "Yamada Denki"),
    ("ドン・キホーテ", "shopping", "Don Quijote"),
    ("ドンキホーテ", "shopping", "Don Quijote"),
    ("don quijote", "shopping", "Don Quijote"),
    ("ニトリ", "shopping", "Nitori"),
    ("nitori", "shopping", "Nitori"),
    ("ダイソー", "shopping", "Daiso"),
    ("daiso", "shopping", "Daiso"),
    ("セリア", "shopping", "Seria"),
    ("ユニクロ", "shopping", "Uniqlo"),
    ("gu", "shopping", "GU"),
    ("ジーユー", "shopping", "GU"),
    ("無印良品", "shopping", "MUJI"),
    ("メルカリ", "shopping", "Mercari"),
    ("mercari", "shopping", "Mercari"),
    ("楽天市場", "shopping", "Rakuten Ichiba"),
    ("rakuten ichiba", "shopping", "Rakuten Ichiba"),
    ("zozotown", "shopping", "ZOZOTOWN"),
    # JP Drugstores & Medical
    ("マツモトキヨシ", "health_medical", "Matsumoto Kiyoshi"),
    ("matsumoto kiyoshi", "health_medical", "Matsumoto Kiyoshi"),
    ("ウエルシア", "health_medical", "Welcia"),
    ("スギ薬局", "health_medical", "Sugi Pharmacy"),
    ("ツルハドラッグ", "health_medical", "Tsuruha Drug"),
    ("サンドラッグ", "health_medical", "Sundrug"),
    ("薬局", "health_medical", "Pharmacy"),
    ("病院", "health_medical", "Hospital"),
    ("クリニック", "health_medical", "Clinic"),
    ("歯科", "health_medical", "Dental Clinic"),
    # JP Remittance
    ("ディコミュニケーションズ", "family_support", "DCOM"),
    ("デイコミユニケーシヨンス", "family_support", "DCOM"),
    ("sbiレミット", "family_support", "SBI Remit"),
    ("キョウダイ", "family_support", "Kyodai Remittance"),
    ("仕送り", "family_support", "Family Remittance"),
)

# ---------------------------------------------------------------------------
# VN Zone: (pattern, category_slug, canonical_brand)
# ---------------------------------------------------------------------------
_VN_RAW: tuple[tuple[str, str, str], ...] = (
    # VN Coffee, Tea & Dining Chains
    ("phuc long", "food_dining", "Phuc Long"),
    ("phúc long", "food_dining", "Phuc Long"),
    ("highlands coffee", "food_dining", "Highlands Coffee"),
    ("highlands", "food_dining", "Highlands Coffee"),
    ("the coffee house", "food_dining", "The Coffee House"),
    ("katinat", "food_dining", "Katinat"),
    ("trung nguyen", "food_dining", "Trung Nguyen"),
    ("trung nguyên", "food_dining", "Trung Nguyen"),
    ("phe la", "food_dining", "Phe La"),
    ("phê la", "food_dining", "Phe La"),
    ("gong cha", "food_dining", "Gong Cha"),
    ("koi the", "food_dining", "KOI The"),
    ("sasin", "food_dining", "Sasin"),
    ("haidilao", "food_dining", "Haidilao"),
    ("gogi house", "food_dining", "GoGi House"),
    ("kichi kichi", "food_dining", "Kichi-Kichi"),
    ("manwah", "food_dining", "Manwah"),
    ("pizza 4p", "food_dining", "Pizza 4P's"),
    ("jollibee", "food_dining", "Jollibee"),
    ("lotteria", "food_dining", "Lotteria"),
    ("befood", "food_dining", "beFood"),
    ("button coffee", "food_dining", "Button Coffee"),
    ("eat factory", "food_dining", "Eat Factory"),
    ("pho thin", "food_dining", "Pho Thin"),
    ("phở thìn", "food_dining", "Pho Thin"),
    # VN Supermarkets & Groceries
    ("winmart", "groceries", "WinMart"),
    ("vinmart", "groceries", "WinMart"),
    ("bach hoa xanh", "groceries", "Bach Hoa Xanh"),
    ("bách hóa xanh", "groceries", "Bach Hoa Xanh"),
    ("coopmart", "groceries", "Co.opmart"),
    ("co.opmart", "groceries", "Co.opmart"),
    ("lotte mart", "groceries", "Lotte Mart"),
    ("emart", "groceries", "Emart"),
    ("big c", "groceries", "GO! / Big C"),
    ("annam gourmet", "groceries", "Annam Gourmet"),
    # VN Transport & Ride-Hailing
    ("grabcar", "transport", "Grab"),
    ("grabbike", "transport", "Grab"),
    ("xanh sm", "transport", "Xanh SM"),
    ("be bike", "transport", "Be"),
    ("be car", "transport", "Be"),
    ("be group", "transport", "Be"),
    ("be", "transport", "Be"),
    ("mai linh", "transport", "Mai Linh"),
    ("vinasun", "transport", "Vinasun"),
    ("vietjet", "travel", "Vietjet Air"),
    ("vietnam airlines", "travel", "Vietnam Airlines"),
    ("bamboo airways", "travel", "Bamboo Airways"),
    # VN Shopping & Retail
    ("tiktok shop", "shopping", "TikTok Shop"),
    ("fpt shop", "shopping", "FPT Shop"),
    ("the gioi di dong", "shopping", "The Gioi Di Dong"),
    ("thế giới di động", "shopping", "The Gioi Di Dong"),
    ("dien may xanh", "shopping", "Dien May Xanh"),
    ("điện máy xanh", "shopping", "Dien May Xanh"),
    ("cellphones", "shopping", "CellphoneS"),
    ("hasaki", "shopping", "Hasaki"),
    ("guardian", "shopping", "Guardian"),
    # VN Health & Medical
    ("pharmacity", "health_medical", "Pharmacity"),
    ("long chau", "health_medical", "Long Chau"),
    ("long châu", "health_medical", "Long Chau"),
    ("an khang", "health_medical", "An Khang"),
    ("hkd pk", "health_medical", "Clinic"),
    ("pk ck", "health_medical", "Clinic"),
    ("phong kham", "health_medical", "Clinic"),
    ("phòng khám", "health_medical", "Clinic"),
    ("nha khoa", "health_medical", "Dental Clinic"),
    ("benh vien", "health_medical", "Hospital"),
    ("bệnh viện", "health_medical", "Hospital"),
    # VN Utilities & Telecom
    ("viettel", "utilities", "Viettel"),
    ("vnpt", "utilities", "VNPT"),
    ("fpt telecom", "utilities", "FPT Telecom"),
    ("mobifone", "utilities", "MobiFone"),
    ("vinaphone", "utilities", "VinaPhone"),
    ("evn", "utilities", "EVN"),
    ("dien luc", "utilities", "EVN"),
    ("điện lực", "utilities", "EVN"),
    ("cap nuoc", "utilities", "Water Utility"),
    ("cấp nước", "utilities", "Water Utility"),
    ("sawaco", "utilities", "SAWACO"),
    # VN Entertainment
    ("cgv", "entertainment", "CGV"),
    ("lotte cinema", "entertainment", "Lotte Cinema"),
    ("galaxy cinema", "entertainment", "Galaxy Cinema"),
    ("bhd", "entertainment", "BHD Star"),
)

# ---------------------------------------------------------------------------
# Financial Rails / Wallets / Cards / Transfers (used by canonical lookup & alias expansion)
# ---------------------------------------------------------------------------
_FINANCIAL_ENTITY_RAW: tuple[tuple[str, str, str], ...] = (
    # Specific card issuers (must precede retail chain names like AEON / Rakuten / PayPay!)
    ("イオンカード", "card_repayment", "AEON Card"),
    ("イオンフィナンシャル", "card_repayment", "AEON Card"),
    ("aeon card", "card_repayment", "AEON Card"),
    ("paypay card", "card_repayment", "PayPay Card"),
    ("paypayカード", "card_repayment", "PayPay Card"),
    ("ペイペイカード", "card_repayment", "PayPay Card"),
    ("rakuten card", "card_repayment", "Rakuten Card"),
    ("楽天カード", "card_repayment", "Rakuten Card"),
    ("smbc card", "card_repayment", "SMBC Card"),
    ("三井住友カード", "card_repayment", "SMBC Card"),
    ("エポスカード", "card_repayment", "EPOS Card"),
    ("epos card", "card_repayment", "EPOS Card"),
    ("jcb card", "card_repayment", "JCB Card"),
    ("amex", "card_repayment", "American Express"),
    # Brokerages & Securities
    ("楽天証券", "investment_savings", "Rakuten Securities"),
    ("ラクテンショウケン", "investment_savings", "Rakuten Securities"),
    ("rakuten securities", "investment_savings", "Rakuten Securities"),
    ("sbi証券", "investment_savings", "SBI Securities"),
    ("sbi securities", "investment_savings", "SBI Securities"),
    # E-wallets & Transfer rails
    ("paypay", "ewallet_topup", "PayPay"),
    ("ペイペイ", "ewallet_topup", "PayPay"),
    ("ﾍﾟｲﾍﾟｲ", "ewallet_topup", "PayPay"),
    ("rakuten pay", "ewallet_topup", "Rakuten Pay"),
    ("楽天ペイ", "ewallet_topup", "Rakuten Pay"),
    ("merpay", "ewallet_topup", "Merpay"),
    ("メルペイ", "ewallet_topup", "Merpay"),
    ("wise", "ewallet_topup", "Wise"),
    ("momo", "ewallet_topup", "MoMo"),
    ("zalopay", "ewallet_topup", "ZaloPay"),
    # Major Banks
    ("mufg", "internal_transfer", "MUFG Bank"),
    ("三菱ufj", "internal_transfer", "MUFG Bank"),
    ("smbc", "internal_transfer", "SMBC Bank"),
    ("三井住友銀行", "internal_transfer", "SMBC Bank"),
    ("mizuho", "internal_transfer", "Mizuho Bank"),
    ("みずほ銀行", "internal_transfer", "Mizuho Bank"),
    ("ゆうちょ", "internal_transfer", "Japan Post Bank"),
    ("yucho", "internal_transfer", "Japan Post Bank"),
    ("rakuten bank", "internal_transfer", "Rakuten Bank"),
    ("楽天銀行", "internal_transfer", "Rakuten Bank"),
    ("tpbank", "internal_transfer", "TPBank"),
    ("vietcombank", "internal_transfer", "Vietcombank"),
    ("techcombank", "internal_transfer", "Techcombank"),
)

_GLOBAL_PATTERNS = _compile_word_patterns(_GLOBAL_RAW)
_JP_PATTERNS = _compile_word_patterns(_JP_RAW)
_VN_PATTERNS = _compile_word_patterns(_VN_RAW)
_FINANCIAL_PATTERNS = _compile_word_patterns(_FINANCIAL_ENTITY_RAW)

# Precomputed brand -> tuple of known patterns across all zones
_BRAND_ALIASES_INDEX: dict[str, tuple[str, ...]] = {}
_BRAND_NORMALIZED_NAME_MAP: dict[str, str] = {}
_temp_aliases: dict[str, list[str]] = defaultdict(list)
for _table in (_FINANCIAL_ENTITY_RAW, _JP_RAW, _VN_RAW, _GLOBAL_RAW):
    for _pat, _slug, _brand in _table:
        if _pat not in _temp_aliases[_brand]:
            _temp_aliases[_brand].append(_pat)
        _BRAND_NORMALIZED_NAME_MAP[_brand.lower()] = _brand
for _brand, _plist in _temp_aliases.items():
    _BRAND_ALIASES_INDEX[_brand] = tuple(_plist)

# ---------------------------------------------------------------------------
# Sub-Brand Parent Hierarchy (`$0`, ADR-002 v2.1)
# Strictly maps consumer sub-services -> parent brand.
# NEVER include negative/financial traps (`PayPay Card`, `AEON Card`, `Rakuten Card`, `Matsuya
# Ginza`)!
# ---------------------------------------------------------------------------
BRAND_PARENT_MAP: dict[str, str] = {
    "Amazon Prime": "Amazon",
    "Apple iCloud": "Apple",
    "Apple Services": "Apple",
    "GrabFood": "Grab",
    "YouTube Premium": "Google",
}

_BRAND_PARENT_LOW: dict[str, str] = {k.lower(): v for k, v in BRAND_PARENT_MAP.items()}
_PARENT_TO_CHILDREN: dict[str, tuple[str, ...]] = {}
_temp_children: dict[str, list[str]] = defaultdict(list)
for _child, _parent in BRAND_PARENT_MAP.items():
    if _child not in _temp_children[_parent.lower()]:
        _temp_children[_parent.lower()].append(_child)
for _p_low, _clist in _temp_children.items():
    _PARENT_TO_CHILDREN[_p_low] = tuple(_clist)


def get_parent_brand(brand: str) -> str | None:
    """Return parent canonical brand for a sub-brand (e.g. 'Amazon Prime' -> 'Amazon')."""
    if not brand:
        return None
    return _BRAND_PARENT_LOW.get(brand.strip().lower())


def get_child_brands(brand: str) -> list[str]:
    """Return child sub-brands under a parent brand (e.g. 'Amazon' -> ['Amazon Prime'])."""
    if not brand:
        return []
    return list(_PARENT_TO_CHILDREN.get(brand.strip().lower(), ()))


def expand_brand_family(brand: str) -> list[str]:
    """Expand a brand downward to `[brand, *child_brands]` (never expands upward)."""
    clean = (brand or "").strip()
    if not clean:
        return []
    canonical = _BRAND_NORMALIZED_NAME_MAP.get(clean.lower(), clean)
    children = get_child_brands(canonical)
    return list(dict.fromkeys([canonical, *children]))


def get_brand_aliases(brand: str) -> list[str]:
    """Return known lexicon aliases for a canonical brand name."""
    if not brand:
        return []
    canonical = _BRAND_NORMALIZED_NAME_MAP.get(brand.strip().lower(), brand.strip())
    return list(_BRAND_ALIASES_INDEX.get(canonical, ()))


_JP_SCRIPT_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_VN_DIACRITIC_RE = re.compile(
    r"[ăâđêôơưàáạảãầấậẩẫằắặẳẵèéẹẻẽềếệểễìíịỉĩòóọỏõồốộổỗờớợởỡùúụủũừứựửữỳýỵỷỹ]",
    re.IGNORECASE,
)

# Short ambiguous tokens requiring extra boundary guards
_STRICT_SHORT_TOKENS: frozenset[str] = frozenset({"be", "gu", "ok"})

# Financial card-issuer suffix guard preventing e.g. `イオンカード引落` matching `AEON` grocery
_CARD_BILLING_GUARD_RE = re.compile(
    r"(?:カード|card|フィナンシャル|クレジット|credit|引落|口座振替|リボ|キャッシング)",
    re.IGNORECASE,
)


def _normalize_haystack(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text).strip()
    zres = normalize_zengin_descriptor(nfkc)
    return f"{nfkc} {zres.normalized_for_matching}".strip()


class MultilingualBrandLexicon:
    """Deterministic ($0) NFKC, word-boundary-safe lexicon (`GLOBAL | JP | VN`)."""

    def lookup(
        self,
        merchant: str,
        *,
        currency: str = "JPY",
        tx_type: str = "expense",
    ) -> BrandMatch | None:
        """Look up a retail/service merchant for `$0` category & canonical brand resolution."""
        if not merchant or tx_type not in ("expense", "refund"):
            return None

        haystack = _normalize_haystack(merchant)
        ccy = (currency or "").upper()
        has_jp = ccy == "JPY" or bool(_JP_SCRIPT_RE.search(haystack))
        has_vn = ccy == "VND" or bool(_VN_DIACRITIC_RE.search(haystack))

        if has_jp:
            hit = self._scan(_JP_PATTERNS, haystack, zone="JP")
            if hit is not None:
                return hit

        if has_vn:
            hit = self._scan(_VN_PATTERNS, haystack, zone="VN")
            if hit is not None:
                return hit

        return self._scan(_GLOBAL_PATTERNS, haystack, zone="GLOBAL")

    def lookup_canonical_brand(
        self,
        merchant: str,
        *,
        currency: str = "JPY",
        tx_type: str | None = None,
    ) -> CanonicalBrandHit | None:
        """Resolve canonical brand across ALL tx_types (including transfers/wallets/cards)."""
        if not merchant or not merchant.strip():
            return None

        haystack = _normalize_haystack(merchant)

        # 1. Check financial/card/wallet entities first when card/transfer cues apply
        fin_hit = self._scan(_FINANCIAL_PATTERNS, haystack, zone="FINANCIAL")
        # Prefer financial entity for transfers, card repayments, or wallet charges
        if fin_hit is not None and (
            tx_type in ("transfer", "adjustment")
            or fin_hit.category_slug in ("card_repayment", "ewallet_topup", "investment_savings")
            or _CARD_BILLING_GUARD_RE.search(haystack)
        ):
            return CanonicalBrandHit(
                canonical_brand=fin_hit.canonical_brand or fin_hit.matched_pattern,
                matched_pattern=fin_hit.matched_pattern,
                aliases=_BRAND_ALIASES_INDEX.get(fin_hit.canonical_brand or "", ()),
                category_slug=fin_hit.category_slug,
                zone=fin_hit.zone,
            )

        # 2. Retail / dining / utility / transit zones
        ccy = (currency or "").upper()
        has_jp = ccy == "JPY" or bool(_JP_SCRIPT_RE.search(haystack)) or not ccy
        has_vn = ccy == "VND" or bool(_VN_DIACRITIC_RE.search(haystack)) or not ccy

        for flag, patterns, zone in (
            (has_jp, _JP_PATTERNS, "JP"),
            (has_vn, _VN_PATTERNS, "VN"),
            (True, _GLOBAL_PATTERNS, "GLOBAL"),
        ):
            if not flag:
                continue
            hit = self._scan(patterns, haystack, zone=zone)
            if hit is not None and hit.canonical_brand:
                return CanonicalBrandHit(
                    canonical_brand=hit.canonical_brand,
                    matched_pattern=hit.matched_pattern,
                    aliases=_BRAND_ALIASES_INDEX.get(hit.canonical_brand, ()),
                    category_slug=hit.category_slug,
                    zone=zone,
                )

        # 3. Fallback to financial entity hit (e.g. bank name mentioned on expense/income)
        if fin_hit is not None and fin_hit.canonical_brand:
            return CanonicalBrandHit(
                canonical_brand=fin_hit.canonical_brand,
                matched_pattern=fin_hit.matched_pattern,
                aliases=_BRAND_ALIASES_INDEX.get(fin_hit.canonical_brand, ()),
                category_slug=fin_hit.category_slug,
                zone=fin_hit.zone,
            )

        return None

    def expand_brand_aliases(self, query: str) -> tuple[str | None, list[str]]:
        """Expand a user query (VN/Romaji/EN/JP) into `(canonical_brand, known_aliases)`."""
        if not query or not query.strip():
            return None, []
        norm = unicodedata.normalize("NFKC", query).strip()
        low = norm.lower()

        # Direct canonical brand name match (e.g. "Matsuya", "Matsuya Ginza", "Gyomu Super")
        if low in _BRAND_NORMALIZED_NAME_MAP:
            brand = _BRAND_NORMALIZED_NAME_MAP[low]
            return brand, list(_BRAND_ALIASES_INDEX.get(brand, ()))

        # Pattern-based canonical brand lookup across ALL zones (no currency restriction)
        haystack = _normalize_haystack(norm)
        for patterns, zone in (
            (_FINANCIAL_PATTERNS, "FINANCIAL"),
            (_JP_PATTERNS, "JP"),
            (_VN_PATTERNS, "VN"),
            (_GLOBAL_PATTERNS, "GLOBAL"),
        ):
            hit = self._scan(patterns, haystack, zone=zone)
            if hit is not None and hit.canonical_brand:
                return hit.canonical_brand, list(_BRAND_ALIASES_INDEX.get(hit.canonical_brand, ()))

        return None, []

    @staticmethod
    def _scan(
        patterns: tuple[tuple[re.Pattern[str], str, str, str], ...],
        haystack: str,
        *,
        zone: str,
    ) -> BrandMatch | None:
        lower_hay = haystack.lower().strip()
        for pat, slug, raw_key, brand in patterns:
            if pat.search(haystack):
                # Guard: never let `イオン` / `aeon` retail grocery match `イオンカード` / `AEON
                # Card`
                if brand == "AEON" and _CARD_BILLING_GUARD_RE.search(haystack):
                    continue
                # Guard: never let `Matsuya` dining match `松屋銀座` / `松屋浅草` department stores
                if brand == "Matsuya" and re.search(
                    r"(?:松屋銀座|松屋浅草|matsuya\s*(?:ginza|asakusa))", haystack, re.IGNORECASE
                ):
                    continue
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
                    canonical_brand=brand,
                    aliases=_BRAND_ALIASES_INDEX.get(brand, ()),
                )
        return None


_DEFAULT_LEXICON = MultilingualBrandLexicon()


def lookup_brand_lexicon(
    merchant: str,
    *,
    currency: str = "JPY",
    tx_type: str = "expense",
) -> BrandMatch | None:
    """Module-level singleton helper for $0 multilingual brand lookup (`expense`/`refund`)."""
    return _DEFAULT_LEXICON.lookup(merchant, currency=currency, tx_type=tx_type)


def lookup_canonical_brand(
    merchant: str,
    *,
    currency: str = "JPY",
    tx_type: str | None = None,
) -> CanonicalBrandHit | None:
    """Module-level helper returning canonical brand across ALL tx_types (incl. transfers)."""
    return _DEFAULT_LEXICON.lookup_canonical_brand(merchant, currency=currency, tx_type=tx_type)


def expand_brand_aliases(query: str) -> tuple[str | None, list[str]]:
    """Module-level helper expanding a user query to `(canonical_brand, aliases)`."""
    return _DEFAULT_LEXICON.expand_brand_aliases(query)
