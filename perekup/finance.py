"""Integer RUB accounting. Reservations are planning records, never payments."""
from decimal import Decimal, ROUND_HALF_UP
from .core import money, economics, now

SCHEMA = '''
CREATE TABLE IF NOT EXISTS capital_reservations(
 vehicle_id INTEGER PRIMARY KEY REFERENCES vehicles(id),
 listing_id INTEGER NOT NULL REFERENCES listings(id),
 purchase INTEGER NOT NULL CHECK(purchase>0),
 costs INTEGER NOT NULL CHECK(costs>=0), at TEXT NOT NULL);
'''


def available(c, budget, vehicle_id=None):
    """Exclude this vehicle's existing reservation when repricing the same car."""
    money(budget)
    c.execute(SCHEMA)
    reserved = c.execute(
        'SELECT COALESCE(SUM(purchase+costs),0) FROM capital_reservations '
        'WHERE (? IS NULL OR vehicle_id<>?)', (vehicle_id, vehicle_id)).fetchone()[0]
    return max(0, budget-reserved)


def scenarios(prices, purchase, costs, days):
    """Owner-supplied scenarios; no implied calibration or actual income."""
    if set(prices) != {'asking', 'retail', 'quick', 'exit'}:
        raise ValueError('Нужны четыре сценарные цены')
    money(purchase); money(costs)
    if not purchase or type(days) is not int or days <= 0 or days > 3650:
        raise ValueError('Укажите положительную закупку и срок 1–3650 дней')
    capital = purchase+costs
    result = {}
    for kind, resale in prices.items():
        money(resale)
        profit = resale-capital
        result[kind] = {'resale': resale, 'profit': profit,
                        'roi_percent': str((Decimal(profit)*100/Decimal(capital)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)),
                        'profit_per_day': str((Decimal(profit)/Decimal(days)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)),
                        'days': days, 'break_even': capital}
    return result


class CapitalBook:
    def __init__(self, runtime):
        self.runtime = runtime
        self.store = runtime.store
        with self.store.db() as c:
            c.execute(SCHEMA)

    def summary(self):
        with self.store.db() as c:
            budget = c.execute('SELECT budget FROM runtime_settings WHERE id=1').fetchone()[0]
            rows = [dict(r) for r in c.execute('SELECT * FROM capital_reservations ORDER BY vehicle_id')]
            reserved = sum(r['purchase']+r['costs'] for r in rows)
            return {'budget': budget, 'reserved': reserved, 'available': max(0, budget-reserved),
                    'overcommitted': max(0, reserved-budget), 'reservations': rows}

    def reserve(self, listing_id, purchase):
        money(purchase)
        if not purchase:
            raise ValueError('Укажите сумму закупки')
        with self.store.db() as c:
            r = c.execute('SELECT * FROM listings WHERE id=?', (listing_id,)).fetchone()
            if not r or r['resale'] is None:
                raise ValueError('Нужна карточка с оценкой и расходами')
            if r['paused'] or c.execute('SELECT 1 FROM contact_stops WHERE vehicle_id=?', (r['vehicle_id'],)).fetchone():
                raise ValueError('Контакт остановлен')
            budget = c.execute('SELECT budget FROM runtime_settings WHERE id=1').fetchone()[0]
            cap = min(economics(r['resale'], purchase, r['costs'], r['target'])['ceiling'],
                      max(0, available(c, budget, r['vehicle_id'])-r['costs']))
            if purchase > cap:
                raise ValueError('Закупка выше потолка или недостаточно свободного капитала с учётом расходов')
            c.execute('INSERT INTO capital_reservations VALUES(?,?,?,?,?) '
                      'ON CONFLICT(vehicle_id) DO UPDATE SET listing_id=excluded.listing_id, '
                      'purchase=excluded.purchase,costs=excluded.costs,at=excluded.at',
                      (r['vehicle_id'], listing_id, purchase, r['costs'], now()))
            self.store._audit(c, 'capital_reserved_by_owner', listing_id)

    def release(self, listing_id):
        with self.store.db() as c:
            r = c.execute('SELECT vehicle_id FROM listings WHERE id=?', (listing_id,)).fetchone()
            if not r:
                raise ValueError('Карточка не найдена')
            c.execute('DELETE FROM capital_reservations WHERE vehicle_id=?', (r[0],))
            self.store._audit(c, 'capital_released_by_owner', listing_id)
