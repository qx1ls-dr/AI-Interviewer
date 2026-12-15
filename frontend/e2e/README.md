# Сквозные проверки интерфейса

Подготовьте зависимости сервера и клиента из каталога `frontend/`.

```sh
uv sync --locked --project ../backend
npm ci
npx playwright install chromium
npx playwright test
```

Для одного профиля передайте `--project=demo-desktop`, `--project=demo-mobile` или `--project=protected-desktop`. Если Chromium уже установлен отдельно, укажите путь к его исполняемому файлу в переменной `PLAYWRIGHT_EXECUTABLE_PATH`.

Playwright собирает клиент и запускает FastAPI и Vite Preview на локальных портах 18880–18883. Каждый запуск получает отдельные файлы SQLite в `node_modules/.cache/` и работает с синтетическими данными через `FakeProvider`. При сбое снимок экрана и трассировка сохраняются в `node_modules/.cache/playwright-results/`.
