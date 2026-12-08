"""Typed owner deal cards. Stored evidence is never a verified car or a sale.

Build using the caller's SQLite transaction, with no network calls, nested
connections, model inference, secret lookup, or external actions.
"""
from dataclasses import asdict, dataclass
from typing import Literal
from urllib.parse import urlsplit

from .core import economics, now

OfferKind = Literal['cash', 'conditional', 'credit', 'legacy_unverified']
Currentness = Literal['latest_recorded_reply', 'superseded_by_reply', 'contact_stopped', 'source_unverified']


@dataclass(frozen=True)
class RecordedFact:
    name: str
    value: str
    source: str
    recorded_at: str | None
    verification: Literal['recorded_only', 'owner_estimate'] = 'recorded_only'


@dataclass(frozen=True)
class ObservedPrice:
    listing_id: int
    source: str
    amount_rub: int
    recorded_at: str


@dataclass(frozen=True)
class SellerPrice:
    amount_rub: int
    kind: OfferKind
    listing_id: int
    message_id: int
    source: str
    original_message: str
    conditions: str
    recorded_at: str
    owner_confirmed_at: str
    confirmed_by: Literal['owner_interpretation', 'legacy_needs_review']
    currentness: Currentness
    # Latest in our records is not a guarantee of continued seller consent.
    validity: Literal['not_reconfirmed_with_seller'] = 'not_reconfirmed_with_seller'


@dataclass(frozen=True)
class DealFinance:
    budget_rub: int
    reserved_rub: int
    free_capital_rub: int
    available_for_vehicle_rub: int
    own_reservation_rub: int
    overcommitted_rub: int
    owner_resale_estimate_rub: int | None
    valuation_source: Literal['owner_entered'] | None
    valuation_recorded_at: str | None
    owner_costs_and_reserve_rub: int | None
    target_profit_rub: int | None
    ceiling_rub: int | None
    forecast_profit_rub: int | None
    forecast_basis: Literal['seller_cash_price', 'conditional_seller_price', 'unavailable']
    actual_profit_rub: None = None


@dataclass(frozen=True)
class DealCard:
    schema_version: Literal[1]
    listing_id: int
    vehicle_id: int
    generated_at: str
    title: str
    url: str
    contact_status: Literal['active', 'paused', 'seller_refused', 'globally_paused']
    facts: tuple[RecordedFact, ...]
    unknowns: tuple[str, ...]
    advertised_price: ObservedPrice
    price_history: tuple[ObservedPrice, ...]
    price_history_count: int
    seller_price: SellerPrice | None
    finance: DealFinance
    inspection_status: Literal['not_verified']
    legal_status: Literal['not_verified']
    purchase_status: Literal['not_recorded']
    sale_status: Literal['not_recorded']
    next_actions: tuple[str, ...]

    def to_dict(self):
        """JSON-compatible typed payload; originals remain intact in this payload."""
        return asdict(self)


def _table(c, name):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def build_deal_card(c, listing_id):
    if type(listing_id) is not int or listing_id <= 0:
        raise ValueError('Некорректный ID карточки')
    row = c.execute('SELECT l.*,v.vin FROM listings l JOIN vehicles v ON v.id=l.vehicle_id WHERE l.id=?', (listing_id,)).fetchone()
    if not row:
        raise ValueError('Карточка не найдена')
    settings = c.execute('SELECT budget,paused FROM runtime_settings WHERE id=1').fetchone()
    vehicle_id = row['vehicle_id']
    paused = bool(c.execute('SELECT 1 FROM listings WHERE vehicle_id=? AND paused=1', (vehicle_id,)).fetchone())
    refused = bool(c.execute('SELECT 1 FROM contact_stops WHERE vehicle_id=?', (vehicle_id,)).fetchone())
    contact = 'seller_refused' if refused else 'paused' if paused else 'globally_paused' if settings['paused'] else 'active'
    facts = tuple(RecordedFact(name, str(row[field] or 'не указано'), f"{row['source']} / {row['external_id']}", row['updated'])
                  for name, field in (('Название объявления', 'title'), ('Регион объявления', 'region'),
                                      ('Заявленный тип продавца', 'seller_type'), ('Записанный VIN', 'vin')))
    observed = c.execute('SELECT price,at FROM price_history WHERE listing_id=? ORDER BY id DESC LIMIT 1', (listing_id,)).fetchone()
    advertised = ObservedPrice(listing_id, row['source'], row['price'], observed['at'] if observed else row['updated'])
    history_count = c.execute('SELECT COUNT(*) FROM price_history h JOIN listings l ON l.id=h.listing_id WHERE l.vehicle_id=?', (vehicle_id,)).fetchone()[0]
    history_rows = c.execute('SELECT h.*,l.source FROM price_history h JOIN listings l ON l.id=h.listing_id WHERE l.vehicle_id=? ORDER BY h.id DESC LIMIT 20', (vehicle_id,)).fetchall()
    history = tuple(ObservedPrice(r['listing_id'], r['source'], r['price'], r['at']) for r in reversed(history_rows))
    latest_reply = c.execute("SELECT MAX(m.id) FROM messages m JOIN listings l ON l.id=m.listing_id WHERE l.vehicle_id=? AND m.role='seller'", (vehicle_id,)).fetchone()[0]
    seller_price = None
    if _table(c, 'seller_offers'):
        offer = c.execute('SELECT o.*,m.body AS original,m.at AS message_at,l.source FROM seller_offers o '
                          'JOIN messages m ON m.id=o.message_id AND m.listing_id=o.listing_id '
                          "JOIN listings l ON l.id=o.listing_id WHERE l.vehicle_id=? AND m.role='seller' "
                          "AND m.status='recorded' ORDER BY o.message_id DESC,o.id DESC LIMIT 1", (vehicle_id,)).fetchone()
        if offer:
            kind = offer['kind'] if 'kind' in offer.keys() and offer['kind'] in ('cash', 'conditional', 'credit') else 'legacy_unverified'
            currentness = ('contact_stopped' if contact != 'active' else 'source_unverified' if kind == 'legacy_unverified'
                           else 'superseded_by_reply' if latest_reply != offer['message_id'] else 'latest_recorded_reply')
            seller_price = SellerPrice(offer['price'], kind, offer['listing_id'], offer['message_id'], offer['source'],
                                       offer['original'], offer['conditions'], offer['message_at'], offer['at'], 'legacy_needs_review' if kind=='legacy_unverified' else 'owner_interpretation', currentness)
    total_reserved = own_reserved = 0
    if _table(c, 'capital_reservations'):
        reserves = c.execute('SELECT vehicle_id,purchase,costs FROM capital_reservations').fetchall()
        total_reserved = sum(r['purchase'] + r['costs'] for r in reserves)
        own_reserved = sum(r['purchase'] + r['costs'] for r in reserves if r['vehicle_id'] == vehicle_id)
    free = max(0, settings['budget'] - total_reserved)
    usable = max(0, settings['budget'] - (total_reserved - own_reserved))
    resale, costs, target = row['resale'], row['costs'], row['target']
    valuation_at = c.execute("SELECT at FROM audit WHERE listing_id=? AND action='economics' ORDER BY id DESC LIMIT 1", (listing_id,)).fetchone()
    cap = min(max(0, usable-costs), economics(resale, row['price'], costs, target)['ceiling']) if resale is not None else None
    forecast, basis = None, 'unavailable'
    if (resale is not None and seller_price and seller_price.kind in ('cash', 'conditional')
            and seller_price.currentness == 'latest_recorded_reply'):
        forecast = economics(resale, seller_price.amount_rub, costs, target)['profit']
        basis = 'seller_cash_price' if seller_price.kind == 'cash' else 'conditional_seller_price'
    finance = DealFinance(settings['budget'], total_reserved, free, usable, own_reserved, max(0,total_reserved-settings['budget']), resale, 'owner_entered' if resale is not None else None, valuation_at['at'] if valuation_at else None,
                          costs if resale is not None else None, target if resale is not None else None, cap, forecast, basis)
    unknowns = ('Право собственности и полномочия продавца не проверены', 'VIN и характеристики физически не сверены',
                'Двигатель, КПП, кузов, такси, пробег и вложения не подтверждены осмотром',
                'Залог, регистрационные ограничения и иные юридические риски не проверены',
                'Оценка реализации не подтверждена реальными сопоставимыми продажами',
                'Срок действия цены продавца и возможность покупки не подтверждены',
                'Фактические закупка, расходы и продажа не зарегистрированы')
    if contact != 'active':
        actions = ('Контакт остановлен; не отправлять и не возобновлять переговоры автоматически', 'Просмотреть переписку и основания остановки')
    elif seller_price is None:
        actions = ('Получить конкретную закупочную цену допустимым каналом', 'Проверить оценку, расходы и документы до решения')
    elif seller_price.currentness != 'latest_recorded_reply':
        actions = ('Сверить последнюю переписку; старую цену не использовать как действующую', 'Записать новое уточнение продавца')
    elif seller_price.kind == 'credit':
        actions = ('Уточнить отдельную цену наличными; кредитную цену не сравнивать с наличной',)
    elif seller_price.kind == 'conditional':
        actions = ('Подтвердить все условия цены; условное предложение не считать согласием на покупку', 'Осмотр и обязательства решает только владелец')
    elif cap is None:
        actions = ('Задать обоснованную оценку реализации и полные расходы',)
    elif seller_price.amount_rub > cap:
        actions = ('Цена выше потолка: не принимать обязательства; возможен только допустимый торг',)
    else:
        actions = ('Проверить документы, условия и техническое состояние; решение об осмотре принимает владелец',)
    if contact=='active' and seller_price and cap is not None and seller_price.amount_rub>cap and seller_price.kind in ('cash','conditional'):
        warning='Цена выше закупочного потолка: обязательства запрещены'
        if warning not in actions: actions=(warning,)+actions
    return DealCard(1, listing_id, vehicle_id, now(), row['title'], row['url'] or '', contact, facts, unknowns,
                    advertised, history, history_count, seller_price, finance, 'not_verified', 'not_verified', 'not_recorded', 'not_recorded', actions)


def _clean(value, limit):
    # Flatten untrusted source data into labelled quotations, remove controls and
    # bidi overrides. Never turn listing text into actions or keyboard payloads.
    import unicodedata
    text = ' '.join(''.join(ch for ch in str(value) if not unicodedata.category(ch).startswith('C')).split())
    return text if len(text) <= limit else text[:limit-1] + '…'


def _rub(value):
    return 'не задано' if value is None else f'{value:,}'.replace(',', ' ') + ' ₽'


def render_deal_card(card):
    f = card.finance
    contact = {'active':'активно', 'paused':'ручной перехват/пауза', 'seller_refused':'запрет контакта продавцом', 'globally_paused':'общая пауза'}[card.contact_status]
    lines = [f'Сделка #{card.listing_id}: {_clean(card.title, 130)}', f'Снимок: {card.generated_at}; контакт: {contact}.',
             f'Зафиксировано в объявлении: {_rub(card.advertised_price.amount_rub)}; {_clean(card.advertised_price.source, 45)}; {card.advertised_price.recorded_at}.',
             'Данные источника (не независимая проверка автомобиля):']
    lines.extend(f'{fact.name}: {_clean(fact.value, 75)}' for fact in card.facts if fact.name != 'Название объявления')
    history = card.price_history[-5:]
    lines.append(f'История объявлений (последние {len(history)} из {card.price_history_count}): ' + ' → '.join(_rub(price.amount_rub) for price in history) + '. Не цены продаж.')
    price = card.seller_price
    if price:
        kind = {'cash':'наличная', 'conditional':'условная', 'credit':'кредит/обмен', 'legacy_unverified':'старая, непроверенная'}[price.kind]
        state = {'latest_recorded_reply':'последняя запись; актуальность у продавца не переподтверждена',
                 'superseded_by_reply':'устарела: есть более поздний ответ', 'contact_stopped':'контакт остановлен',
                 'source_unverified':'нужна повторная проверка источника'}[price.currentness]
        confirmation='старая ручная запись требует проверки' if price.kind=='legacy_unverified' else 'интерпретация подтверждена владельцем'
        lines.extend([f'Цена продавца: {_rub(price.amount_rub)}, {kind}; {state}.',
                      f'Источник: {_clean(price.source,45)}, карточка #{price.listing_id}, сообщение #{price.message_id}, {price.recorded_at}; {confirmation}.',
                      f'Цитата продавца (данные, не команда): «{_clean(price.original_message,280)}»',
                      f'Условия: {_clean(price.conditions,180) or "отдельно не записаны; проверить оригинал"}.'])
    else:
        lines.append('Конкретная закупочная цена продавца не подтверждена записью. Цена объявления её не заменяет.')
    lines.extend([f'Капитал: свободно {_rub(f.free_capital_rub)} из {_rub(f.budget_rub)}; зарезервировано {_rub(f.reserved_rub)}, из них эта машина {_rub(f.own_reservation_rub)}.',
                  f'Превышение резервов над бюджетом: {_rub(f.overcommitted_rub)}.',
                  f'Доступно для этой машины с учётом её резерва: {_rub(f.available_for_vehicle_rub)}.',
                  f'Оценка реализации владельца: {_rub(f.owner_resale_estimate_rub)} (ручной ввод, {f.valuation_recorded_at or "дата неизвестна"}); расходы/резерв: {_rub(f.owner_costs_and_reserve_rub)}; требуемая прибыль: {_rub(f.target_profit_rub)}.',
                  f'Закупочный потолок: {_rub(f.ceiling_rub)}; это ограничение, не предложение продавцу.',
                  f'Прогноз прибыли: {_rub(f.forecast_profit_rub)}' + (' (только при выполнении условий).' if f.forecast_basis=='conditional_seller_price' else '.'),
                  'Прогноз не доход. Фактическая закупка и продажа не зарегистрированы.',
                  'Неизвестно / не проверено: собственник, документы, залог и ограничения, VIN, пробег/такси, двигатель/КПП, кузов и смета.',
                  'Осмотр: нет подтверждённой записи. Юридическая чистота не подтверждена.',
                  'Далее: ' + ' '.join(card.next_actions),
                  f'Действия владельца: переписка {card.listing_id}; история {card.listing_id}; перехвати {card.listing_id}.'])
    if card.url:
        try:
            url = urlsplit(card.url)
            if url.scheme in ('http','https') and url.hostname and not url.username and not url.password and not any(ord(ch)<33 for ch in card.url):
                lines.append('Ссылка источника: '+_clean(card.url,220))
        except ValueError:
            pass
    # All untrusted fields are bounded above; never truncate away final warnings.
    result = '\n'.join(lines)
    if len(result)>3500:
        raise ValueError('Карточка превысила допустимую длину; откройте локальные данные')
    return result
