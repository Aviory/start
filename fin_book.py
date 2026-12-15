"""FIN RUJI/USDC book validation shared by the portable and local panels."""
from decimal import Decimal, InvalidOperation, ROUND_CEILING

PROBE = 10_000_000  # 0.1 RUJI or 0.1 USDC, in 1e-8 units


def prices(bid, ask):
    try:
        if not all(isinstance(x, (str, Decimal)) for x in (bid, ask)):
            raise ValueError('Некорректный тип цены FIN')
        values = Decimal(bid), Decimal(ask)
    except InvalidOperation as exc:
        raise ValueError('Не удалось прочитать цены FIN') from exc
    if not all(x.is_finite() and x > 0 for x in values):
        raise ValueError('Нужны две положительные цены FIN')
    return values


def valid_book(snapshot):
    # При открытии FIN в блоке 29112505 покупки исполнялись выше лучшей
    # продажи. Пересечение описывает цены. Доступность определяют флаги
    # сети и независимые симуляции на одном блоке, включая весь объём.
    try:
        bid, ask = prices(snapshot['bid'], snapshot['ask'])
        return snapshot['crossed'] is (bid >= ask)
    except (KeyError, TypeError, ValueError):
        return False


def check_probes(bid, ask, sell_a, buy_a, sell_b, buy_b, *, tick=None):
    """Compare gross simulated prices on each side independently of the spread."""
    bid, ask = prices(bid, ask)

    def amounts(row):
        out, fee = int(row['returned']), int(row['fee'])
        if out <= 0 or fee < 0 or abs((out + fee) * Decimal('0.0015') - fee) > 2:
            raise ValueError('Не подтверждена комиссия FIN')
        return out, fee

    sell, buy = amounts(sell_a), amounts(buy_a)
    if (sell, buy) != (amounts(sell_b), amounts(buy_b)):
        raise ValueError('Узлы расходятся по ценам FIN')
    sell_price = Decimal(sum(sell)) / PROBE
    buy_price = Decimal(PROBE) / sum(buy)
    # Block 29112511: an ask of 0.1015 represented a gross buy at 0.1014067.
    # Accept this only if rounding UP to the configured four significant
    # figures reproduces the ask exactly. Never widen the RUJI sale tolerance.
    tolerance = Decimal('0.0005')
    ask_matches = abs(buy_price / ask - 1) <= tolerance
    if not ask_matches and tick == 4 and bid >= ask:
        step = Decimal(1).scaleb(buy_price.adjusted() - tick + 1)
        ask_matches = buy_price.quantize(step, rounding=ROUND_CEILING) == ask
    if abs(sell_price / bid - 1) > tolerance or not ask_matches:
        raise ValueError('Симуляции не подтверждают обе стороны стакана')
