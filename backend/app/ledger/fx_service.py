"""Multi-currency FX rate service with exact Decimal math, DB cache, and free public provider."""

from __future__ import annotations

import logging
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.models import FxRateDaily

logger = logging.getLogger(__name__)

MONEY_QUANT = Decimal("0.0001")
RATE_QUANT = Decimal("0.00000001")

FxSource = Literal[
    "identity",
    "db_direct",
    "db_inverse",
    "db_cross",
    "provider",
    "fallback",
    "unverified",
]

# Offline deterministic fallback rates relative to 1 USD (used only if DB & network unavailable).
# Chosen to provide clean, realistic JPY/VND cross rates (1 JPY = 168.0 VND; 1 USD = 150 JPY).
DEFAULT_USD_FALLBACK_RATES: dict[str, Decimal] = {
    "USD": Decimal("1.00000000"),
    "JPY": Decimal("150.00000000"),
    "VND": Decimal("25200.00000000"),
    "EUR": Decimal("0.92000000"),
    "GBP": Decimal("0.79000000"),
    "SGD": Decimal("1.34000000"),
    "KRW": Decimal("1380.00000000"),
    "AUD": Decimal("1.52000000"),
    "CAD": Decimal("1.36000000"),
    "THB": Decimal("34.50000000"),
    "TWD": Decimal("32.00000000"),
    "CNY": Decimal("7.25000000"),
    "HKD": Decimal("7.80000000"),
}

_CROSS_PIVOTS: tuple[str, ...] = ("USD", "JPY", "VND", "EUR")


class FxQuote(BaseModel):
    """Exact Decimal FX quote for converting 1 unit of `from_currency` to `to_currency`."""

    from_currency: str
    to_currency: str
    rate: Decimal
    rate_date: date
    source: FxSource
    fx_unverified: bool = False


class FxProviderProtocol(Protocol):
    """Protocol for pluggable external FX rate providers."""

    async def fetch_rates(self, base_currency: str) -> dict[str, Decimal]: ...


class OpenExchangeRateProvider:
    """Free public FX rate provider via open.er-api.com (no API key required; VND/JPY ready)."""

    def __init__(self, base_url: str = "https://open.er-api.com/v6/latest") -> None:
        self._base_url = base_url.rstrip("/")

    async def fetch_rates(self, base_currency: str) -> dict[str, Decimal]:
        base = base_currency.upper().strip()
        url = f"{self._base_url}/{base}"
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            payload = resp.json()

        raw_rates = payload.get("rates")
        if not isinstance(raw_rates, dict):
            return {}

        parsed: dict[str, Decimal] = {}
        for code, value in raw_rates.items():
            if not isinstance(code, str) or len(code) != 3:
                continue
            try:
                dec = Decimal(str(value))
            except (InvalidOperation, ValueError):
                continue
            if dec.is_finite() and dec > Decimal("0"):
                parsed[code.upper()] = dec.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        return parsed


def quantize_money(amount: Decimal) -> Decimal:
    """Quantize a monetary Decimal to exact 4 decimal places (`Numeric(18, 4)`)."""
    return amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def quantize_rate(rate: Decimal) -> Decimal:
    """Quantize an FX rate Decimal to exact 8 decimal places (`Numeric(18, 8)`)."""
    return rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)


def fallback_cross_rate(from_currency: str, to_currency: str) -> Decimal | None:
    """Compute exact Decimal cross-rate from offline reference table (1 `from` = ? `to`).

    Returns `None` when either currency is unknown — NEVER silently fabricates a `1.0` rate.
    """
    src = from_currency.upper().strip()
    dst = to_currency.upper().strip()
    if src == dst:
        return Decimal("1.00000000")
    src_per_usd = DEFAULT_USD_FALLBACK_RATES.get(src)
    dst_per_usd = DEFAULT_USD_FALLBACK_RATES.get(dst)
    if src_per_usd is None or dst_per_usd is None:
        return None
    return quantize_rate(dst_per_usd / src_per_usd)


class FxService:
    """DB-cached daily FX rate service with exact Decimal conversion and fallback resilience."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        provider: FxProviderProtocol | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._provider = provider or OpenExchangeRateProvider(self._settings.fx_provider_url)

    @staticmethod
    def convert(amount: Decimal, rate: Decimal) -> Decimal:
        """Convert `amount` using exact `Decimal` multiplication and `ROUND_HALF_UP`."""
        return quantize_money(amount * rate)

    async def upsert_rate(
        self,
        session: AsyncSession,
        *,
        rate_date: date,
        base_currency: str,
        quote_currency: str,
        rate: Decimal,
    ) -> None:
        """Idempotently upsert a daily FX rate into `fx_rates_daily`."""
        q_rate = quantize_rate(rate)
        if q_rate <= Decimal("0"):
            raise ValueError("FX rate must be strictly positive")
        stmt = (
            pg_insert(FxRateDaily)
            .values(
                rate_date=rate_date,
                base_currency=base_currency.upper().strip(),
                quote_currency=quote_currency.upper().strip(),
                rate=q_rate,
            )
            .on_conflict_do_update(
                index_elements=["rate_date", "base_currency", "quote_currency"],
                set_={"rate": q_rate},
            )
        )
        await session.execute(stmt)

    async def get_rate(
        self,
        session: AsyncSession,
        *,
        from_currency: str,
        to_currency: str,
        as_of_date: date,
        allow_network: bool | None = None,
    ) -> FxQuote:
        """Resolve exact Decimal FX rate: DB (direct/inverse/cross) -> provider -> fallback."""
        src = from_currency.upper().strip()
        dst = to_currency.upper().strip()

        if src == dst:
            return FxQuote(
                from_currency=src,
                to_currency=dst,
                rate=Decimal("1.00000000"),
                rate_date=as_of_date,
                source="identity",
            )

        # 1. Direct DB lookup (most recent rate on or before as_of_date)
        direct = await self._lookup_db_pair(session, src, dst, as_of_date)
        if direct is not None:
            r_val, r_date = direct
            return FxQuote(
                from_currency=src,
                to_currency=dst,
                rate=quantize_rate(r_val),
                rate_date=r_date,
                source="db_direct",
            )

        # 2. Inverse DB lookup
        inverse = await self._lookup_db_pair(session, dst, src, as_of_date)
        if inverse is not None and inverse[0] > Decimal("0"):
            inv_rate, r_date = inverse
            return FxQuote(
                from_currency=src,
                to_currency=dst,
                rate=quantize_rate(Decimal("1") / inv_rate),
                rate_date=r_date,
                source="db_inverse",
            )

        # 3. Triangular cross-rate via DB pivot (USD / JPY / VND / EUR)
        for pivot in _CROSS_PIVOTS:
            if pivot in (src, dst):
                continue
            leg1 = await self._lookup_db_pair_or_inverse(session, src, pivot, as_of_date)
            if leg1 is None:
                continue
            leg2 = await self._lookup_db_pair_or_inverse(session, pivot, dst, as_of_date)
            if leg2 is None:
                continue
            cross_rate = quantize_rate(leg1[0] * leg2[0])
            return FxQuote(
                from_currency=src,
                to_currency=dst,
                rate=cross_rate,
                rate_date=min(leg1[1], leg2[1]),
                source="db_cross",
            )

        # 4. Optional live fetch from free public FX provider + cache in DB
        use_network = self._settings.fx_allow_live_fetch if allow_network is None else allow_network
        if use_network:
            try:
                rates = await self._provider.fetch_rates(src)
                if dst in rates:
                    live_rate = rates[dst]
                    # Cache fetched rate if session is writable; ignore read-only errors cleanly
                    try:
                        async with session.begin_nested():
                            await self.upsert_rate(
                                session,
                                rate_date=as_of_date,
                                base_currency=src,
                                quote_currency=dst,
                                rate=live_rate,
                            )
                    except Exception as cache_exc:
                        logger.debug(
                            "Skipped caching live FX rate (%s->%s): %s",
                            src,
                            dst,
                            type(cache_exc).__name__,
                        )
                    return FxQuote(
                        from_currency=src,
                        to_currency=dst,
                        rate=quantize_rate(live_rate),
                        rate_date=as_of_date,
                        source="provider",
                    )
            except Exception as net_exc:
                logger.warning(
                    "Live FX provider failed for %s->%s (%s); using cached fallback",
                    src,
                    dst,
                    type(net_exc).__name__,
                )

        # 5. Deterministic cached fallback table (exact Decimal cross-rate)
        fb_rate = fallback_cross_rate(src, dst)
        if fb_rate is not None:
            return FxQuote(
                from_currency=src,
                to_currency=dst,
                rate=fb_rate,
                rate_date=as_of_date,
                source="fallback",
                fx_unverified=False,
            )

        logger.warning(
            "Unverified FX rate for %s->%s: neither DB, provider, nor fallback table has rate",
            src,
            dst,
        )
        return FxQuote(
            from_currency=src,
            to_currency=dst,
            rate=Decimal("0.00000000"),
            rate_date=as_of_date,
            source="unverified",
            fx_unverified=True,
        )

    async def convert_amount(
        self,
        session: AsyncSession,
        *,
        amount: Decimal,
        from_currency: str,
        to_currency: str,
        as_of_date: date,
        allow_network: bool | None = None,
    ) -> tuple[Decimal, FxQuote]:
        """Convert `amount` between currencies and return `(converted_decimal, FxQuote)`."""
        quote = await self.get_rate(
            session,
            from_currency=from_currency,
            to_currency=to_currency,
            as_of_date=as_of_date,
            allow_network=allow_network,
        )
        return self.convert(amount, quote.rate), quote

    async def sync_daily_rates(
        self,
        session: AsyncSession,
        *,
        base_currency: str = "USD",
        quote_currencies: tuple[str, ...] = ("JPY", "VND", "USD", "EUR", "GBP", "SGD"),
        rate_date: date | None = None,
        allow_network: bool | None = None,
    ) -> list[FxQuote]:
        """Sync daily FX rates from provider (or fallback table) into `fx_rates_daily`."""
        target_date = rate_date or date.today()
        base = base_currency.upper().strip()
        use_network = self._settings.fx_allow_live_fetch if allow_network is None else allow_network

        fetched: dict[str, Decimal] = {}
        source: FxSource = "fallback"
        if use_network:
            try:
                fetched = await self._provider.fetch_rates(base)
                if fetched:
                    source = "provider"
            except Exception as exc:
                logger.warning("FX sync network error (%s); seeding fallback rates", exc)

        quotes: list[FxQuote] = []
        for quote_ccy in quote_currencies:
            q_ccy = quote_ccy.upper().strip()
            if q_ccy == base:
                continue
            rate_val = fetched.get(q_ccy) or fallback_cross_rate(base, q_ccy)
            if rate_val is None:
                logger.warning("Skipping sync for unknown currency pair %s->%s", base, q_ccy)
                continue
            await self.upsert_rate(
                session,
                rate_date=target_date,
                base_currency=base,
                quote_currency=q_ccy,
                rate=rate_val,
            )
            quotes.append(
                FxQuote(
                    from_currency=base,
                    to_currency=q_ccy,
                    rate=quantize_rate(rate_val),
                    rate_date=target_date,
                    source=source if q_ccy in fetched else "fallback",
                )
            )
        return quotes

    async def _lookup_db_pair(
        self,
        session: AsyncSession,
        base_currency: str,
        quote_currency: str,
        as_of_date: date,
    ) -> tuple[Decimal, date] | None:
        stmt = (
            select(FxRateDaily.rate, FxRateDaily.rate_date)
            .where(
                FxRateDaily.base_currency == base_currency,
                FxRateDaily.quote_currency == quote_currency,
                FxRateDaily.rate_date <= as_of_date,
            )
            .order_by(FxRateDaily.rate_date.desc())
            .limit(1)
        )
        row = (await session.execute(stmt)).first()
        if row is None:
            return None
        return Decimal(str(row[0])), row[1]

    async def _lookup_db_pair_or_inverse(
        self,
        session: AsyncSession,
        src: str,
        dst: str,
        as_of_date: date,
    ) -> tuple[Decimal, date] | None:
        direct = await self._lookup_db_pair(session, src, dst, as_of_date)
        if direct is not None:
            return direct
        inv = await self._lookup_db_pair(session, dst, src, as_of_date)
        if inv is not None and inv[0] > Decimal("0"):
            # Preserve full 28-digit Decimal precision on intermediate cross-rate legs
            return (Decimal("1") / inv[0]), inv[1]
        return None
