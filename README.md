# OLX Hunter

Локальный CLI для отбора импортированных объявлений и анализа через OpenCode Go. Объявления и результаты хранятся на компьютере в SQLite.

## Установка на Windows

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item config.example.toml config.local.toml
Copy-Item .env.example .env
```

Заполните `OPENCODE_API_KEY` в `.env` и настройте `config.local.toml`. Модель по умолчанию `hy4-flash`, при необходимости измените её ID в разделе `[ai]`. OpenCode Go описывает сервис как предназначенный для кодинговых агентов, поэтому доступ к анализу объявлений зависит от политики и настроек сервиса. [Документация OpenCode Go](https://opencode.ai/docs/console/go)

## Использование

Сохраните в `data/import/listings.json` массив JSON с полями `url`, `title`, `price_kzt`, `city`, `published_at`, `description` и `attributes`. Пример структуры находится в `tests/fixtures/listing.json`. Дата должна включать часовой пояс. Для настоящего запуска укажите актуальную дату публикации. Карточки с неизвестной ценой, городом или датой сохраняются в историю с причиной пропуска.

```powershell
olx-hunter scan --input data/import/listings.json
olx-hunter scan --input data/import/listings.json --ai
olx-hunter history
olx-hunter history --run-id 1
olx-hunter export --run-id 1 --output data/reports/run-1.csv
python -m pytest
```

Без `--ai` выполняется локальный отбор и используются найденные в кэше оценки. Новый запрос в модель отправляется с `--ai`, до 20 попыток за запуск и 50 в сутки UTC. Цена, текст и критерии входят в ключ кэша. Итоги каждого запуска сохраняются отдельно.

После неудачной или прерванной попытки для явного повтора добавьте `--retry-failed`. Всего допускается две попытки для одного набора данных.

В модель передаются тема, параметры, заголовок, описание, цена и характеристики. Программа удаляет из текста типичные телефоны, адреса электронной почты и ссылки, но автоматическое удаление контактов может пропустить нестандартные записи. Проверяйте текст перед импортом. Ключ, локальные данные и отчёты исключены из Git.

Текущий источник - ручной импорт. Автоматический поиск OLX пока не реализован. API и доступность `hy4-flash` с вашим ключом требуют живой проверки. [FAQ OLX Partner API](https://developer.olx.kz/articles/faq) · [robots.txt OLX.kz](https://www.olx.kz/robots.txt)
