# Predict.fun бот на 5-минутки BTC/ETH и 15-минутки акций: стартер v2 на Python

> **Раскрытие:** в `.env.example` стоит `REF_CODE=0FTJU`, это реферальный код Predict.fun команды PolyBotIndex (кошельку −10% к тейкер-ставке, нам доля комиссий). Он используется только если вы сами запустите `python3 preflight.py --bind-ref` и подтвердите; `REF_CODE=` убирает шаг совсем. В ордера код не добавляется.

[English README](README.md) · документация API: [docs/predict-fun-5m-bot-guide.md](docs/predict-fun-5m-bot-guide.md)

Стартер для коротких раундов Up/Down на **Predict.fun (BNB Chain)**: 5m BTC/ETH и 15m NVDA / MSFT / SPY / AVGO. Внутри боевой клиент соединения, риск-слой, жизненный цикл раундов и read-only MCP-сервер для Claude Code, Cursor и Codex. Все факты мы сверили с [официальной документацией для разработчиков](https://dev.predict.fun/llms.txt) и живым API 30.12.2026.

## Запуск за минуту (без ключа и кошелька)

```bash
git clone https://github.com/polybotindex/predict-fun-5m-btc-bot-starter
cd predict-fun-5m-btc-bot-starter
make demo           # живой testnet Predict.fun, ~30 секунд
make demo-offline   # то же на сохранённых реальных снимках testnet, без сети
```

Демо проходит 5 шагов: таблица комиссий и EV, расписание раундов, определение протокола LEGACY/PREDICT со стаканами, WebSocket со сжатием и heartbeat, бумажная стратегия через риск-слой.

## Что внутри

Шесть модулей, каждый можно забрать в свой проект отдельно.

| Файл | Что делает |
|---|---|
| `client.py` | REST без зависимостей: ожидание по `RateLimit-Reset` при 429 (заголовка `Retry-After` нет), ретраи с джиттером, определение протокола рынка через категорию |
| `ws_stream.py` | WebSocket: принудительный `permessage-deflate`, ответ на heartbeat, переподключение по `system/reconnect`, бэкофф 0-1-2-4-8-10 с + джиттер, ресинк стакана через REST |
| `risk.py` | dry-run по умолчанию, детерминированный `client_order_id` и `salt`, лимиты позиции и дневного убытка, kill-switch, отмена ордеров при обрыве |
| `round_lifecycle.py` | поиск серии по тикеру и интервалу, фазы раунда, правило 2 минут для GTD, правило ничьей, торговая сессия США, заготовка авто-redeem |
| `fee_ev.py` | официальные формулы комиссий PREDICT и LEGACY, EV тейкера и мейкера, точка безубыточности |
| `mcp/server.py` | read-only MCP: `get_book`, `get_round_schedule`, `estimate_ev`, `compare_venues`, `get_fee_tape` |

## Главное, что ломает ботов на Predict.fun

Восемь ловушек, на которых бот обычно падает в первый же день. Все они уже закрыты в коде.

1. **Сжатие WebSocket.** Без `permessage-deflate` сервер пока пускает, но на каждую подписку шлёт `notice.code=compression_required` с датой, после которой рукопожатие получит HTTP 400. В `websockets` нельзя ставить `compression=None`, в `aiohttp` нужен `compress=15`.
2. **Heartbeat.** Каждые 15 секунд надо вернуть `{"method":"heartbeat","data":X}`, иначе сервер закроет соединение.
3. **Пропущенные сообщения не повторяются.** После каждого переподключения подписаться заново и перечитать стаканы через REST. Стакан приходит целиком, а не диффами.
4. **429 без `Retry-After`.** Ждать столько секунд, сколько в `RateLimit-Reset`, плюс случайная добавка.
5. **Два протокола.** Протокол рынка берётся из категории. PREDICT: ордера в `/v2/orders`, подписывается `positionId`. LEGACY: `/v1/orders`, подписывается `onChainId` и `feeRateBps`.
6. **Комиссия зависит от протокола.** PREDICT: `rate/1e4 × (p(1−p))^exp × shares`, при 200 bps и цене 0.50 это 1.00% от суммы. LEGACY: `rate/1e4 × min(p,1−p) × shares`, это 2.00%. Скидка по рефкоду: ставка × 0.9 с округлением вверх до целого bp.
7. **Ничья.** Раунды Up/Down на PREDICT при равной цене закрываются в Up (50/50 не бывает), на LEGACY ничья даёт 50/50.
8. **GTD живёт минимум 2 минуты.** В последние 2 минуты 5-минутного раунда остаются IOC/FOK.

## Комиссия тейкера при 200 bps, ордер $100

| Цена | PREDICT | PREDICT с рефкодом | LEGACY | Polymarket crypto (модель) |
|---:|---:|---:|---:|---:|
| 0.10 | 1.80% | 1.62% | 2.00% | 4.50% |
| 0.50 | 1.00% | 0.90% | 2.00% | 2.50% |
| 0.90 | 0.20% | 0.18% | 0.22% | 0.50% |

```bash
python3 fee_ev.py --clips 200 --size 100 --price 0.50 --edge-bps 210
python3 fee_ev.py --ev --price 0.52 --prob 0.56 --size 50 --protocol PREDICT
```

## Живая торговля

Реальные ордера уходят только при двух условиях: `LIVE_TRADING=1` в `.env` и ваш собственный подписант (официальный SDK Predict собирает и подписывает EIP-712 ордер). Все ордера идут через `risk.OrderGateway`; хук `gw.on_disconnect` отменяет открытые ордера при обрыве WebSocket. `touch KILL` останавливает новые ордера. Пример кода в разделе "Risk layer & going live" английского README.

## MCP для Claude Code / Cursor / Codex

```json
{ "mcpServers": { "predict-fun-5m-ev": { "command": "python3",
  "args": ["/абсолютный/путь/predict-fun-5m-btc-bot-starter/mcp/server.py"] } } }
```

Сервер только читает: без приватных ключей и JWT, без инструментов для ордеров. Для стаканов mainnet нужен `PREDICT_API_KEY` в env сервера.

## Тесты

```bash
make check   # py_compile + pytest + E2E MCP по stdio + офлайн-демо
```

Материал технический, не финансовая и не юридическая консультация. Ставки комиссий и ограничения по юрисдикциям сверяйте в официальной документации Predict.fun.
