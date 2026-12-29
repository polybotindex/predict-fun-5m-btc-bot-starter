# Бот на 5-минутки BTC для Predict.fun и Polymarket: комиссии, API, реферальный код

> [English version (README.md)](README.md) · Подробный RU-разбор комиссий и API: [polybotindex.com/ru/predict-fun-bot-5m-btc-api-komissii/](https://polybotindex.com/ru/predict-fun-bot-5m-btc-api-komissii/) · Живой EV-калькулятор на 4 площадки: [polybotindex.com/bot-ev-calculator/](https://polybotindex.com/bot-ev-calculator/) · Сырой CSV ликвидности: [data/liquidity-snapshot.csv](data/liquidity-snapshot.csv)

Минимальный открытый Python-стартер для ботов на **5-минутных рынках BTC / ETH Up-or-Down** на **Predict.fun (BNB Chain)** и сравнения комиссий с **Polymarket (Polygon)**, **Limitless (Base)** и **Opinion Trade**. Все скрипты работают в **безопасном read-only режиме по умолчанию**: приватный ключ не требуется, живые ордера не отправляются.

**Раскрытие партнёрского интереса (проверено 2026-12-30):** этот репозиторий поддерживает команда [PolyBotIndex](https://polybotindex.com/). В примерах указан наш реферальный код Predict.fun **`0FTJU`** (ссылка: `https://predict.fun?ref=0FTJU`). При привязке до первой сделки он даёт вашему кошельку официальную скидку **-10% на переменную тейкер-комиссию (`×0.9`)** без доплаты, а проекту PolyBotIndex начисляется 10% партнёрской доли от комиссий и 10% Predict Points согласно [официальной документации Invites](https://docs.predict.fun/knowledge-base/invites). Код полностью опционален: в `.env` можно вписать свой код или оставить поле пустым.

---

## 1. Математика комиссий на 5-минутках BTC (Polymarket vs Predict.fun)

На объёме **200 тейкер-сделок в день × $100 по цене $0.50 (`$600,000` в месяц)**:

| Площадка | Сеть | Официальная формула Taker | Пик при `$0.50` | Расход в месяц (`$600k`) | Maker-комиссия и рибейты |
|---|---|---|---:|---:|---|
| **Polymarket (5m крипто)** | Polygon | `Shares × 0.05 × p × (1 - p)` | `2.50%` (до `4.50%` при `10¢`) | `$15,000` | `0%` maker; рибейты только от `$200k` 30d wV |
| **Limitless (COLLATERAL)** | Base | `5% × (1 - p)` | `2.50%` | `$15,000` | `0%` maker (стакан тонкий, работать лимитками) |
| **Opinion Trade** | BNB Chain | Переменная + минимум `$0.25` за сделку | Порог `$0.25` | Убивает мелкие клипы `<$25` | `0%` maker + 50% авто-рибейт |
| **Predict.fun (без кода)** | BNB Chain | `Shares × rateBps × min(p, 1 - p)` | `2.00%` | `$12,000` | `0%` maker + `25%–30%` авто-рибейт с `$0` + Venus yield |
| **Predict.fun (код `0FTJU`)** | BNB Chain | `Shares × rateBps × min(p, 1 - p) × 0.9` | **`1.80%`** | **`$10,800`** | **Экономия `$1,200/мес` против базы и `$4,200/мес` против Polymarket** |

*Примечание по юрисдикциям (проверено 2026-12-30):* Polymarket включает Россию в список ограниченных юрисдикций в официальных Terms of Service. «Без KYC» на крипто-интерфейсе не отменяет правила ToS; сверяйте раздел Eligibility любой выбранной площадки до депозита.

---

## 2. Три главные ловушки API Predict.fun (уже исправлены в коде)

1. **WebSocket `HTTP 400` на `wss://ws.predict.fun/ws`:** сервер Predict.fun требует расширение **RFC 7692 `permessage-deflate`** при рукопожатии. В Python `websockets` нужно явно передать `compression="deflate"` (в `aiohttp`: `compress=15`). Это уже прописано в [`ws_stream.py`](ws_stream.py) и [`preflight.py`](preflight.py).
2. **`HTTP 429` без заголовка `Retry-After`:** при превышении лимита запросов API возвращает заголовок **`RateLimit-Reset`** (Unix timestamp или секунды), а не стандартный `Retry-After`. Функция `parse_rate_limit_wait()` в [`preflight.py`](preflight.py) корректно ждёт сброс лимита.
3. **Апрувы `isYieldBearing` и одноразовая привязка реф-кода:** для рынков с доходностью Venus нужно апрувить и стандартные, и yield-bearing CTF/NegRisk контракты. А скидка `-10%` через `POST /v1/account/referral` привязывается **строго один раз на свежем кошельке до первой сделки** (задним числом привязать нельзя).

---

## 3. Запускаемый пример в режиме чтения (без приватного ключа)

Установка зависимостей:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### Шаг А. Расчёт EV и точки безубыточности (работает локально без API-ключа)

```bash
python3 fee_ev.py --clips 200 --size 100 --price 0.50 --edge-bps 210
```

### Шаг Б. Проверка REST-задержки, `RateLimit-Reset` и WS `permessage-deflate` (read-only)

```bash
python3 preflight.py
```

### Шаг В. Минимальный read-only скрипт проверки открытого тестового REST API и расчёта комиссии

Можно запустить прямо в терминале без ключей и кошелька (ходит в публичный testnet Predict.fun и считает комиссию с кодом `0FTJU` и без него):

```python
import json, urllib.request

# 1. Read-only запрос 3 активных рынков на публичном тестнете Predict.fun (ключ не нужен)
req = urllib.request.Request(
    "https://api-testnet.predict.fun/v1/markets?first=3",
    headers={"User-Agent": "predict-5m-bot-ru-readonly/1.0", "Accept": "application/json"},
)
with urllib.request.urlopen(req, timeout=10) as r:
    markets = json.loads(r.read().decode()).get("data", [])

for m in markets:
    print(f"id={m.get('id')} | feeRateBps={m.get('feeRateBps')} | {m.get('title')}")

# 2. Точный расчёт тейкер-комиссии по официальной формуле docs.predict.fun
def predict_taker_fee_usd(notional_usd: float, price: float, rate_bps: int = 200, has_ref: bool = True) -> float:
    shares = notional_usd / price
    raw_fee = shares * (rate_bps / 10_000) * min(price, 1.0 - price)
    return raw_fee * (0.9 if has_ref else 1.0)

base = predict_taker_fee_usd(100.0, 0.50, rate_bps=200, has_ref=False)
disc = predict_taker_fee_usd(100.0, 0.50, rate_bps=200, has_ref=True)
print(f"Ордер $100 @ 0.50: без кода = ${base:.2f} | с кодом 0FTJU (-10%) = ${disc:.2f}")
```

---

## 4. Опционально: привязка реферального кода `0FTJU` через API до первой сделки

Если вы запускаете нового бота на свежем EOA-кошельке и хотите зафиксировать скидку `-10%` на тейкер-комиссии (`×0.9`), укажите `PREDICT_API_KEY`, `PREDICT_JWT` и `PREDICT_REFERRAL_CODE=0FTJU` в `.env` (или замените на свой код) и выполните:

```bash
python3 preflight.py --bind-ref
```

Эквивалентный прямой `curl`-запрос (вызывается один раз строго до первого ордера):

```bash
curl -X POST "https://api.predict.fun/v1/account/referral" \
  -H "x-api-key: $PREDICT_API_KEY" \
  -H "Authorization: Bearer $PREDICT_JWT" \
  -H "Content-Type: application/json" \
  -d '{"data": {"referralCode": "0FTJU"}}'
```

*Материал носит технический характер и не заменяет финансовую или юридическую консультацию. Актуальные ставки комиссий и ограничения по юрисдикциям всегда сверяйте в официальной документации [docs.predict.fun](https://docs.predict.fun/the-basics/predict-fees-and-limits) и [docs.polymarket.com](https://docs.polymarket.com/polymarket-learn/trading/fees).*
