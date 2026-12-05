# OLX Hunter

Локальный CLI для поиска и анализа объявлений OLX. Объявления и результаты хранятся на компьютере в SQLite.

## Установка на Windows

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m playwright install chromium
if (!(Test-Path config.local.toml)) { Copy-Item config.example.toml config.local.toml }
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

Заполните `LLM_API_KEY` в `.env` и настройте `config.local.toml`.

## Использование

Программа открывает первую страницу результатов по `query`, проверяет наличие всех слов запроса в заголовке, отбирает город, цену и дату, затем открывает до 20 подходящих карточек. Между переходами она ждёт не менее трёх секунд. При ограничении OLX сбор останавливается, а уже полученные карточки сохраняются.

```powershell
olx-hunter scan --ai
olx-hunter scan --ai --limit 3
olx-hunter scan --input data/import/listings.json --ai
olx-hunter history
olx-hunter history --run-id 1
olx-hunter export --run-id 1 --output data/reports/run-1.csv
python -m pytest
```

Без `--ai` выполняется локальный отбор и используются найденные в кэше оценки. Новый запрос в модель отправляется с `--ai`, до 20 попыток за запуск и 50 в сутки UTC. Цена, текст и критерии входят в ключ кэша. Итоги каждого запуска сохраняются отдельно.

Для импорта вместо поиска сохраните в `data/import/listings.json` массив JSON с полями `url`, `title`, `price_kzt`, `city`, `published_at`, `description` и `attributes`. Пример находится в `tests/fixtures/listing.json`. Дата должна включать часовой пояс.

После неудачной или прерванной попытки для явного повтора добавьте `--retry-failed`. Всего допускается две попытки для одного набора данных.

В модель передаются тема, параметры, заголовок, описание, цена и характеристики. Программа удаляет из текста типичные телефоны, адреса электронной почты и ссылки, но автоматическое удаление контактов может пропустить нестандартные записи. Проверяйте текст перед импортом. Ключ, локальные данные и отчёты исключены из Git.

OLX может изменить разметку или ограничить автоматический доступ. Дата берётся из текста карточки и может отражать обновление объявления. Сейчас проверяется первая страница поиска. [FAQ OLX Partner API](https://developer.olx.kz/articles/faq) · [robots.txt OLX.kz](https://www.olx.kz/robots.txt)
